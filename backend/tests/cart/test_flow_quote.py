"""The number on the form's pay button is the number the diner is charged.

⚠️ THIS FILE EXISTS BECAUSE THE GUARANTEE MOVED AND THE PRICE DID NOT.
`order_flow_v2.exchange` showed the flat fee and `navigation.place` asked a
courier afterwards. That was safe only while a flow submission went through
`checkout.review`, which quotes before it asks for a confirmation. Since "a
diner who is about to pay is not asked to confirm first", `_review_or_place`
skips that screen wherever diner payments are on — so CONFIRM's footer became
the last number read before a payment link was minted, and it was an estimate.

    saved address, quoted     the button names the quote, and it is pinned
    saved address, no quote   the button names nothing; `place` may re-quote
    typed address             not final until the pick, so it names nothing
    flat fee / own rider      no courier in the path, so the flat fee is real

⚠️ AND THE PIN IS READ FROM THE SESSION, NEVER FROM THE SUBMISSION. It is a
price; a payload that could name one would be the §5 rule broken through the
one door left open.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import select

from app.cart.service import CartService
from app.chat import navigation, order_flow_v2 as v2
from app.chat.address import AddressBook
from app.core.config import settings
from app.core.money import rupees
from app.delivery import registry
from app.delivery.fake import FakeCourier
from app.models.delivery import CourierAccount, CourierProvider
from app.models.order import Order
from app.models.whatsapp import ChannelProvider, ConnectionStatus, WhatsAppAccount
from tests.cart.conftest import DINER

HOME = "Flat 402, Sai Residency, Road No 5, Banjara Hills"

# Real coordinates 3.5 km apart, so the fake prices off the map when it is not
# told what to charge.
KITCHEN_LAT, KITCHEN_LNG = 17.4126, 78.4392
DOOR_LAT, DOOR_LNG = 17.4239, 78.4738


# ------------------------------------------------------------------ setting up


async def _account(db, restaurant):
    row = WhatsAppAccount(
        # ⚠️ **§231: AN ENDPOINT-BACKED FLOW NEEDS A REGISTERED KEY.** Meta
        # encrypts the exchange with whatever key the SENDING NUMBER holds,
        # so `offer` declines when there is none rather than sending a form
        # nobody can open.
        flow_key_uploaded_at=datetime(2026, 10, 1, tzinfo=UTC),
        restaurant_id=restaurant.id, provider=ChannelProvider.meta_cloud,
        status=ConnectionStatus.live, phone_number_id="pn-v2",
        cart_flow_id="static-flow", cart_flow_v2_id="v2-flow",
    )
    # ⚠️ NO `row.restaurant = restaurant` — the model has no such attribute, and
    # a fixture that invents one tests a system that does not exist.
    db.add(row)
    await db.commit()
    return row


async def _kitchen(db, restaurant):
    restaurant.latitude, restaurant.longitude = KITCHEN_LAT, KITCHEN_LNG
    await db.commit()


async def _home(db, restaurant):
    address = await AddressBook(db).remember(restaurant.id, DINER, HOME)
    address.latitude, address.longitude = DOOR_LAT, DOOR_LNG
    await db.commit()
    return address


async def _courier(db, restaurant, monkeypatch, **kwargs):
    # ⚠️ THE MODE SWITCH IS PART OF "HAS A COURIER" SINCE README §145.
    # `self_delivery` defaults true now, and both `_price_delivery` and
    # `quotable()` check it BEFORE they look for an account — so an account
    # alone no longer puts a restaurant on the quoting path. This state cannot
    # be reached through the API any more; it is written directly because the
    # quoting machinery it exercises is retained, not deleted (README §73).
    restaurant.self_delivery = False
    db.add(CourierAccount(
        restaurant_id=restaurant.id, provider=CourierProvider.fake, enabled=True,
    ))
    await db.commit()
    courier = FakeCourier(**kwargs)
    monkeypatch.setattr(registry, "build_courier", lambda account: courier)
    return courier


async def _cart(db, restaurant, menu):
    await CartService(db).add_item(
        restaurant.id, DINER, menu["chicken_biryani"].id, 1, None
    )


def _paying(monkeypatch, restaurant):
    """The production shape: money is taken, so the footer is a pay button."""
    monkeypatch.setattr(settings, "diner_payments_enabled", True)
    restaurant.cashfree_vendor_id = "rest1"


def _placing(monkeypatch):
    """No payment and no fast checkout, so a submission places immediately."""
    monkeypatch.setattr(settings, "diner_payments_enabled", False)
    monkeypatch.setattr(settings, "ordering_fast_checkout", False)


async def _address_screen(db, account, session, **data):
    return await v2.exchange(db, account, session, SimpleNamespace(
        action="data_exchange", screen=v2.ADDRESS,
        data={"terms": True, **data}, flow_token="tok",
    ))


# ------------------------------------------------------- the saved address


async def test_a_quoted_saved_address_puts_the_real_total_on_the_button(
    db, restaurant, menu, monkeypatch
):
    """⚠️ THE WHOLE POINT. The courier is asked while the diner is still in the
    form, so "Pay ₹…" names the journey's actual price rather than the flat fee
    the cart happened to show."""
    _paying(monkeypatch, restaurant)
    await _kitchen(db, restaurant)
    courier = await _courier(db, restaurant, monkeypatch, fee_paise=9400)
    address = await _home(db, restaurant)
    await _cart(db, restaurant, menu)
    account = await _account(db, restaurant)
    session = await navigation._session(db, restaurant.id, DINER)

    answer = await _address_screen(db, account, session, choice=str(address.id))

    data = answer["data"]
    assert answer["screen"] == v2.CONFIRM
    assert data["delivery_line"] == f"Delivery {rupees(9400)}"
    assert "estimated" not in data["delivery_line"]
    # The flat fee is ₹39, so a button still naming it would be the bug.
    assert "₹39" not in data["total_line"]
    assert data["pay_label"].startswith("Pay ")
    assert data["pay_label"] == f"Pay {data['total_line'].removeprefix('Total ')}"
    assert len(courier.quotes) == 1


async def test_the_quote_on_the_button_is_the_one_the_order_is_billed(
    db, restaurant, menu, monkeypatch
):
    """⚠️ PINNED, NOT RE-ASKED. A second quote is a second number, and the
    order would carry one the diner never saw."""
    _placing(monkeypatch)
    await _kitchen(db, restaurant)
    courier = await _courier(db, restaurant, monkeypatch, fee_paise=9400)
    address = await _home(db, restaurant)
    await _cart(db, restaurant, menu)
    account = await _account(db, restaurant)
    session = await navigation._session(db, restaurant.id, DINER)

    answer = await _address_screen(db, account, session, choice=str(address.id))
    shown = answer["data"]["total_line"]

    await v2.submitted(db, restaurant, DINER, {"step": "confirm"}, session)

    order = (await db.execute(select(Order))).scalars().one()
    assert order.delivery_paise == 9400
    assert f"Total {rupees(order.total_paise)}" == shown
    assert len(courier.quotes) == 1, "the courier was asked a second time"


async def test_a_dearer_quote_the_diner_already_accepted_is_not_asked_about_again(
    db, restaurant, menu, monkeypatch
):
    """⚠️ THE CONFIRMATION IS FOR A NUMBER THEY HAVE NOT SEEN. ₹94 against a
    ₹39 cart used to interrupt; here it was on the button they pressed, so
    interrupting would be asking them to agree to their own answer."""
    _placing(monkeypatch)
    await _kitchen(db, restaurant)
    await _courier(db, restaurant, monkeypatch, fee_paise=9400)
    address = await _home(db, restaurant)
    await _cart(db, restaurant, menu)
    account = await _account(db, restaurant)
    session = await navigation._session(db, restaurant.id, DINER)

    await _address_screen(db, account, session, choice=str(address.id))
    replies = await v2.submitted(db, restaurant, DINER, {"step": "confirm"}, session)

    order = (await db.execute(select(Order))).scalars().one()
    assert order.delivery_paise == 9400
    body = " ".join(str(r) for r in replies)
    assert "₹55" not in body, "the higher-delivery confirmation was sent anyway"
    assert (await navigation._session(db, restaurant.id, DINER)).pending_quote is None


async def test_a_courier_that_did_not_answer_is_not_reported_as_a_price(
    db, restaurant, menu, monkeypatch
):
    """⚠️ NO QUOTE MEANS NO PROMISE. The flat fee stands and `place` may still
    price it, so the screen says estimated rather than naming an amount."""
    _paying(monkeypatch, restaurant)
    await _kitchen(db, restaurant)
    await _courier(db, restaurant, monkeypatch, refuse=True)
    address = await _home(db, restaurant)
    await _cart(db, restaurant, menu)
    account = await _account(db, restaurant)
    session = await navigation._session(db, restaurant.id, DINER)

    answer = await _address_screen(db, account, session, choice=str(address.id))

    assert answer["data"]["pay_label"] == "Place order"
    assert "(estimated)" in answer["data"]["delivery_line"]
    assert "fee_paise" not in navigation._slot(session, v2.SLOT)


# -------------------------------------------------------- the typed address


async def test_a_typed_address_does_not_promise_an_amount_it_cannot_know(
    db, restaurant, menu, monkeypatch
):
    """⚠️ GOOGLE'S CANDIDATES ARE CHOSEN ON THE NEXT SCREEN, so the address is
    not final here and neither is the price. Naming one would be the same
    promise, made earlier."""
    _paying(monkeypatch, restaurant)
    await _kitchen(db, restaurant)
    courier = await _courier(db, restaurant, monkeypatch, fee_paise=9400)
    await _cart(db, restaurant, menu)
    account = await _account(db, restaurant)
    session = await navigation._session(db, restaurant.id, DINER)

    answer = await _address_screen(db, account, session, new_address="12 MG Road")

    assert answer["data"]["pay_label"] == "Place order"
    assert "(estimated)" in answer["data"]["delivery_line"]
    assert courier.quotes == [], "a courier was asked about an address nobody picked"


async def test_a_flat_fee_restaurant_names_its_amount_and_asks_no_courier(
    db, restaurant, menu, monkeypatch
):
    """⚠️ NOT EVERY BILL IS UNCERTAIN. Where the restaurant absorbs whatever a
    courier says, `delivery_fee_paise` IS the settled number — qualifying it
    would make an exact price look like a guess."""
    _paying(monkeypatch, restaurant)
    restaurant.flat_delivery_fee = True
    await db.commit()
    await _kitchen(db, restaurant)
    courier = await _courier(db, restaurant, monkeypatch, fee_paise=9400)
    await _cart(db, restaurant, menu)
    account = await _account(db, restaurant)
    session = await navigation._session(db, restaurant.id, DINER)

    answer = await _address_screen(db, account, session, new_address="12 MG Road")

    assert answer["data"]["delivery_line"] == f"Delivery {rupees(3900)}"
    assert answer["data"]["pay_label"].startswith("Pay ")
    assert courier.quotes == []


# ---------------------------------------------------------------- the pin


async def test_a_pin_that_went_stale_is_re_quoted_rather_than_billed(
    db, restaurant, menu, monkeypatch
):
    """⚠️ A QUOTE HAS A TTL. A form left open over lunch must not bill this
    morning's price for this afternoon's journey."""
    _placing(monkeypatch)
    await _kitchen(db, restaurant)
    courier = await _courier(db, restaurant, monkeypatch, fee_paise=2900)
    address = await _home(db, restaurant)
    await _cart(db, restaurant, menu)
    account = await _account(db, restaurant)
    session = await navigation._session(db, restaurant.id, DINER)

    await _address_screen(db, account, session, choice=str(address.id))

    pending = navigation._slot(session, v2.SLOT)
    pending["fee_expires_at"] = (
        datetime.now(UTC) - timedelta(seconds=1)
    ).isoformat()
    navigation._put_slot(session, v2.SLOT, pending)
    await db.commit()

    await v2.submitted(db, restaurant, DINER, {"step": "confirm"}, session)

    assert len(courier.quotes) == 2, "the stale pin was billed instead of re-quoted"


async def test_the_pinned_fee_cannot_come_from_the_diners_own_submission(
    db, restaurant, menu, monkeypatch
):
    """⚠️ §5, THROUGH THE ONE DOOR THIS CHANGE OPENED. The fee is read from the
    session slot the server wrote; a payload naming one is a claim, not a
    price."""
    _placing(monkeypatch)
    await _kitchen(db, restaurant)
    await _courier(db, restaurant, monkeypatch, fee_paise=9400)
    address = await _home(db, restaurant)
    await _cart(db, restaurant, menu)
    account = await _account(db, restaurant)
    session = await navigation._session(db, restaurant.id, DINER)

    await _address_screen(db, account, session, choice=str(address.id))

    await v2.submitted(
        db, restaurant, DINER,
        {"step": "confirm", "fee_paise": 1, "delivery_paise_override": 1},
        session,
    )

    order = (await db.execute(select(Order))).scalars().one()
    assert order.delivery_paise == 9400


# --------------------------------------- the deployment that has no couriers


async def test_a_saved_address_is_priced_by_distance_and_named_exactly(
    db, restaurant, menu, monkeypatch
):
    """⚠️ THE STATE OF EVERY RESTAURANT ON THIS DEPLOYMENT TODAY (README §146).

    Nothing can quote, and nothing needs to: the kitchen's own rate times 3.9
    km is ₹39, worked out here rather than after the form closes. No courier
    means no timeout and no second number, so the button names the total — the
    one thing a quote could never let it do.
    """
    _paying(monkeypatch, restaurant)
    await _kitchen(db, restaurant)
    address = await _home(db, restaurant)
    await _cart(db, restaurant, menu)
    account = await _account(db, restaurant)
    session = await navigation._session(db, restaurant.id, DINER)

    answer = await _address_screen(db, account, session, choice=str(address.id))

    assert answer["data"]["delivery_line"] == f"Delivery {rupees(3900)}"
    assert "estimated" not in answer["data"]["total_line"]
    assert answer["data"]["pay_label"].startswith("Pay ")


async def test_a_typed_address_shows_the_rate_and_promises_nothing(
    db, restaurant, menu, monkeypatch
):
    """⚠️ THE HALF OF §146 THAT COSTS SOMETHING, STATED HONESTLY.

    A typed address is not resolved yet, so there is no distance and therefore
    no delivery figure — the screen shows the RATE, marks the total an estimate
    and refuses to name an amount on its button. Showing "Delivery included"
    (what a ₹0 delivery line would have rendered as) would be an offer of free
    delivery that the address screen then charges for.
    """
    _paying(monkeypatch, restaurant)
    await _kitchen(db, restaurant)
    await _cart(db, restaurant, menu)
    account = await _account(db, restaurant)
    session = await navigation._session(db, restaurant.id, DINER)

    answer = await _address_screen(db, account, session, new_address="12 MG Road")

    assert answer["data"]["delivery_line"] == f"Delivery {rupees(1000)}/km"
    assert "estimated" in answer["data"]["total_line"]
    assert answer["data"]["pay_label"] == "Place order"


async def test_a_courier_whose_circuit_is_open_is_not_a_reason_to_hedge(
    db, restaurant, menu, monkeypatch
):
    """⚠️ THE REGISTRY'S JUDGEMENT, NOT THE ACCOUNT TABLE'S. An open circuit is
    a courier that will not be asked, so the flat fee is settled for the same
    reason as having none at all — and `place` will reach the same conclusion
    through the same call."""
    _paying(monkeypatch, restaurant)
    await _kitchen(db, restaurant)
    courier = await _courier(db, restaurant, monkeypatch, fee_paise=9400)
    account_row = (await db.execute(select(CourierAccount))).scalars().one()
    account_row.circuit_open_until = datetime.now(UTC) + timedelta(minutes=5)
    await db.commit()
    address = await _home(db, restaurant)
    await _cart(db, restaurant, menu)
    account = await _account(db, restaurant)
    session = await navigation._session(db, restaurant.id, DINER)

    answer = await _address_screen(db, account, session, choice=str(address.id))

    assert answer["data"]["pay_label"].startswith("Pay ")
    assert answer["data"]["delivery_line"] == f"Delivery {rupees(3900)}"
    assert courier.quotes == []
