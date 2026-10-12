"""A single, expiring confirmation of the verified checkout snapshot."""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta

from app.cart.service import CartService
from app.channels import payloads
from app.chat import render
from app.chat.address import AddressBook, AddressResolver, to_json, too_far
from app.core.config import settings
from app.delivery.pricing import quote_at_checkout

SLOT = "checkout_review"
STAGE = "checkout_review"


def enabled(restaurant_id: int) -> bool:
    # §227: every restaurant gets every feature, so the only question left
    # is whether this deployment has fast checkout turned on.
    return settings.ordering_fast_checkout


async def _fingerprint(db, restaurant, diner, address, fee):
    from app.api.diner import _cart_out

    cart = await _cart_out(db, restaurant.id, diner)
    value = {"cart": cart.model_dump(), "address": to_json(address), "fee": fee}
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


async def review(
    db, restaurant, diner, address, *, delivery_paise_override: int | None = None
) -> list[dict]:
    """The confirmation screen, and the quote it is confirming.

    `delivery_paise_override` is a quote this diner HAS ALREADY BEEN SHOWN for
    this address — today only from `order_flow_v2.exchange`, which prices its
    saved-address branch so the form's own button can name a real total.
    Re-quoting here would put a second number in front of somebody who just
    read the first one, which is the mismatch this parameter exists to close.
    """
    from app.chat.navigation import CartNavigation, _put_slot, _session

    nav = CartNavigation(db)
    lines, totals = await nav._view(restaurant.id, diner)
    if not lines or not totals.meets_minimum:
        return await nav._checkout(restaurant, diner)
    # ⚠️ ONLY WHEN THERE IS A KEY TO VERIFY WITH. `Places.configured` states
    # the rule this would otherwise break: "An unconfigured deployment must
    # behave EXACTLY like one where Google found nothing — the verbatim
    # address, no coordinates, no radius check — rather than like one that is
    # broken. That is what makes this feature safe to ship before the key
    # exists." Without a key NO address has coordinates, so refusing here turns
    # every fast checkout into "I couldn't find that address on the map" —
    # a missing dependency becoming a restaurant that cannot take orders.
    #
    # Same conditional `AddressNavigation.use_saved` applies on the older path,
    # and `test_an_ungeocoded_address_takes_the_flat_fee` is why.
    if AddressResolver(db).configured and (
        address.latitude is None or address.longitude is None
    ):
        return [render.address_not_verified()]
    distance = too_far(restaurant, address)
    if distance is not None:
        return [render.too_far_to_deliver(restaurant, distance)]

    fee = totals.delivery_paise
    if delivery_paise_override is not None:
        fee = max(0, int(delivery_paise_override))
    elif not restaurant.self_delivery and not restaurant.flat_delivery_fee:
        quote = await quote_at_checkout(
            db, restaurant, diner, address, order_value_paise=totals.total_paise
        )
        if quote is not None:
            fee = quote.fee_paise
    carts = CartService(db)
    cart = await carts.get_cart(restaurant.id, diner)
    # ⚠️ THE ADDRESS GOES IN, AND FOR A SELF-DELIVERING KITCHEN IT IS WHAT
    # PRICES THIS SCREEN. Their fee is `rate × distance` (README §146), so the
    # totals `_view` produced above carry no delivery line at all — there was no
    # address when they were computed. Repricing with one is what puts a real
    # number under the "Confirm order" button, which is the whole job of this
    # screen; the override still wins on the courier path, where it carries a
    # quote this diner has already been shown.
    priced = await carts.calculate_totals(
        cart, restaurant.id, delivery_paise_override=fee, address=address
    )
    # ⚠️ READ BACK OUT OF THE TOTALS, NOT KEPT FROM ABOVE. What goes into the
    # slot and the fingerprint has to be the fee this screen actually showed —
    # on the per-km path that is the one `calculate_totals` just derived, and
    # pinning the stale `fee` would hand `place` a number the diner never saw.
    fee = priced.delivery_paise
    token = secrets.token_urlsafe(18)
    session = await _session(db, restaurant.id, diner)
    _put_slot(session, SLOT, {
        "token": token,
        "fingerprint": await _fingerprint(db, restaurant, diner, address, fee),
        "fee_paise": fee,
        "expires_at": (datetime.now(UTC) + timedelta(minutes=3)).isoformat(),
        "address_id": address.id,
        "address": None if address.id else to_json(address),
    })
    session.pending_quote = None
    session.stage = STAGE
    await db.commit()
    summary = render.cart_summary(lines, priced)
    body = summary["interactive"]["body"]["text"] + f"\n\nDeliver to: {address.line}"
    # WhatsApp button bodies have a hard 1024-character limit. Keep the full
    # receipt in a text message when a large cart needs more room.
    # ⚠️ NO "ADD ITEMS" BUTTON. It pointed at `more:last`, which opens the
    # paged quantity FLOW — a second flow on the one screen whose whole job is
    # to get a single confirmation. The dishes follow as a list instead, so
    # "Confirm order" is the only control here that opens anything.
    controls = [
        {"id": f"addr:confirm:{token}", "title": "Confirm order"},
        {"id": "cart", "title": "Edit order / address"},
    ]
    from app.chat.navigation import add_items

    extra = await add_items(db, restaurant, diner)
    if len(body) > 1024:
        return [
            payloads.text("", body),
            payloads.buttons("", "Confirm this order?", controls),
            *extra,
        ]
    return [payloads.buttons("", body, controls), *extra]


async def resume(db, restaurant, diner) -> list[dict] | None:
    from app.chat.navigation import AddressNavigation, _session, _slot

    if not enabled(restaurant.id):
        return None
    session = await _session(db, restaurant.id, diner)
    pending = _slot(session, SLOT)
    address = await AddressNavigation(db)._pending_address(restaurant, diner, pending)
    if address is None:
        return None
    return await review(db, restaurant, diner, address)


async def start(db, restaurant, diner, *, new_address=False) -> list[dict] | None:
    from app.chat.navigation import _drop_slot, _session

    if not enabled(restaurant.id):
        return None
    if new_address:
        session = await _session(db, restaurant.id, diner)
        _drop_slot(session, SLOT)
        await db.commit()
        return None
    resumed = await resume(db, restaurant, diner)
    if resumed is not None:
        return resumed
    saved = await AddressBook(db).saved(restaurant.id, diner)
    if len(saved) == 1 and saved[0].latitude is not None and saved[0].longitude is not None:
        return await review(db, restaurant, diner, saved[0])
    return None


async def confirm(db, restaurant, diner, token: str) -> list[dict]:
    from sqlalchemy import select
    from app.models.messaging import DinerSession
    from app.chat.navigation import AddressNavigation, CartNavigation, _drop_slot, _slot

    # Serialize competing confirmations; the cart itself has placement guards.
    session = (await db.execute(select(DinerSession).where(
        DinerSession.restaurant_id == restaurant.id,
        DinerSession.diner_wa_id == diner,
    ).with_for_update())).scalar_one_or_none()
    pending = _slot(session, SLOT) if session else {}
    if not pending or not secrets.compare_digest(str(pending.get("token", "")), token):
        return [payloads.text("", "That confirmation is no longer active. Please review your cart.")]
    address = await AddressNavigation(db)._pending_address(restaurant, diner, pending)
    if address is None:
        _drop_slot(session, SLOT)
        await db.commit()
        return await CartNavigation(db)._checkout(restaurant, diner)
    fee = int(pending["fee_paise"])
    current = await _fingerprint(db, restaurant, diner, address, fee)
    stale = datetime.fromisoformat(pending["expires_at"]) <= datetime.now(UTC)
    if stale or current != pending["fingerprint"]:
        return await review(db, restaurant, diner, address)
    _drop_slot(session, SLOT)
    session.stage = "new"
    await db.commit()
    return await CartNavigation(db).place(
        restaurant, diner, address, delivery_paise_override=fee
    )
