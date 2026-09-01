"""A diner's own order history, and the document for each order.

⚠️ THE WIDEST PUBLIC TOKEN IN THE SYSTEM. `/t/<token>` opens one order; this
opens every order a phone number has ever placed, at every restaurant — what
somebody eats, when, where they live and what they spend. So the tests that
matter here are the ones about what a token does NOT open, and they are written
with TWO diners, because a single-diner fixture makes every such assertion
vacuously true.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.models import Order, OrderItem, Restaurant, UserRole
from app.platform_bot.links import mint_history_token

pytestmark = pytest.mark.asyncio

MINE = "919000000001"
THEIRS = "919000000002"


async def _order(db, restaurant, wa_id: str, code: str, *, demo: bool = False):
    order = Order(
        restaurant_id=restaurant.id,
        code=code,
        diner_wa_id=wa_id,
        diner_name="A Diner",
        subtotal_paise=44000,
        tax_paise=2200,
        delivery_paise=3900,
        total_paise=50100,
        delivery_address_text="12 Road No 1, Banjara Hills",
        is_demo=demo,
    )
    order.items.append(
        OrderItem(name="Chicken Biryani", price_paise=32000, qty=1)
    )
    db.add(order)
    await db.commit()
    await db.refresh(order)
    return order


@pytest.fixture
async def kitchen(db):
    r = Restaurant(slug="spice-route", name="Spice Route Kitchen", tax_rate=0.05)
    db.add(r)
    await db.commit()
    await db.refresh(r)
    return r


def _url(wa_id: str) -> str:
    return f"/api/history/{mint_history_token(wa_id)}"


# ------------------------------------------------------------ what it opens


async def test_a_token_opens_that_diners_orders(client, db, kitchen):
    await _order(db, kitchen, MINE, "ND0000001")
    await _order(db, kitchen, MINE, "ND0000002")

    body = (await client.get(_url(MINE))).json()

    assert {o["code"] for o in body["orders"]} == {"ND0000001", "ND0000002"}
    assert body["orders"][0]["restaurant_name"] == "Spice Route Kitchen"
    assert body["orders"][0]["lines"][0]["name"] == "Chicken Biryani"


async def test_another_diners_orders_are_absent(client, db, kitchen):
    """⚠️ THE ASSERTION THAT NEEDS TWO DINERS TO MEAN ANYTHING.

    `Order.diner_wa_id` is the ONLY scoping predicate on this route — there is
    no restaurant filter to fall back on, so a mistake here exposes everything
    rather than one tenant's share of it.
    """
    await _order(db, kitchen, MINE, "ND0000001")
    await _order(db, kitchen, THEIRS, "ND0000002")

    body = (await client.get(_url(MINE))).json()

    assert [o["code"] for o in body["orders"]] == ["ND0000001"]


async def test_demo_orders_are_never_shown(client, db, kitchen):
    """Seeded fiction. A diner must not find meals they never ate."""
    await _order(db, kitchen, MINE, "ND0000001")
    await _order(db, kitchen, MINE, "ND0000009", demo=True)

    body = (await client.get(_url(MINE))).json()

    assert [o["code"] for o in body["orders"]] == ["ND0000001"]


async def test_a_diner_with_no_orders_gets_an_empty_page_not_an_error(
    client, db, kitchen
):
    assert (await client.get(_url(MINE))).json() == {"orders": []}


# ------------------------------------------------------ what it does not open


@pytest.mark.parametrize(
    "token",
    ["", "nonsense", "a.b.c", "x" * 200],
)
async def test_a_bad_token_is_404(client, db, kitchen, token):
    """⚠️ ONE ANSWER FOR EVERY FAILURE. Expired, forged and never-existed must
    be indistinguishable, or the route is an oracle."""
    response = await client.get(f"/api/history/{token}")

    assert response.status_code == 404


async def test_a_tampered_signature_is_404(client, db, kitchen):
    await _order(db, kitchen, MINE, "ND0000001")
    token = mint_history_token(MINE)

    response = await client.get(f"/api/history/{token[:-4]}AAAA")

    assert response.status_code == 404


async def test_an_expired_token_is_404(client, db, kitchen, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "platform_history_ttl_minutes", 60)
    stale = mint_history_token(
        MINE, now=datetime.now(UTC) - timedelta(minutes=61)
    )

    assert (await client.get(f"/api/history/{stale}")).status_code == 404


async def test_a_console_session_cookie_cannot_open_it(client, db, kitchen):
    """⚠️ SIGNED WITH THE SAME KEY, AND THE `aud` CLAIM IS WHAT KEEPS THEM
    APART. A session token names a user id, which without the check would be
    read straight back as a phone number."""
    from app.core.security import create_session_token

    response = await client.get(f"/api/history/{create_session_token(1)}")

    assert response.status_code == 404


# ------------------------------------------------------------- the document


async def test_an_order_without_an_invoice_yields_a_receipt(
    client, db, kitchen
):
    """⚠️ NOT A LESSER TAX INVOICE — A DIFFERENT DOCUMENT. `is_tax_invoice` is
    False and the GSTIN fields are null rather than blank-filled, so nothing
    downstream can render it with an invoice's heading."""
    order = await _order(db, kitchen, MINE, "ND0000001")

    body = (
        await client.get(f"{_url(MINE)}/document/{order.code}")
    ).json()

    assert body["is_tax_invoice"] is False
    assert body["number"] is None
    assert body["supplier_gstin"] is None
    assert all(line["hsn_sac"] == "" for line in body["lines"])


async def test_a_receipt_still_reconciles(client, db, kitchen):
    """A receipt that hid the tax the diner paid would not add up, and a
    document that does not add up invites distrust of the bill it describes."""
    order = await _order(db, kitchen, MINE, "ND0000001")

    body = (await client.get(f"{_url(MINE)}/document/{order.code}")).json()

    assert (
        body["taxable_paise"] + body["tax_paise"] + body["delivery_paise"]
        == body["total_paise"]
    )
    assert body["tax_paise"] == 2200


async def test_another_diners_order_code_opens_nothing(client, db, kitchen):
    """⚠️ AN ORDER CODE IS NOT A CREDENTIAL. Codes are short and quotable by
    design, so without the ownership check a valid token for one diner would
    open any order in the system."""
    await _order(db, kitchen, MINE, "ND0000001")
    theirs = await _order(db, kitchen, THEIRS, "ND0000002")

    response = await client.get(f"{_url(MINE)}/document/{theirs.code}")

    assert response.status_code == 404


async def test_a_missing_order_is_404(client, db, kitchen):
    assert (
        await client.get(f"{_url(MINE)}/document/ND9999999")
    ).status_code == 404
