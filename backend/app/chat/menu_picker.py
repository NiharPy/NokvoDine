"""A paged quantity form: several menu additions in a single submission."""
from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.cart import batch
from app.cart.pipeline import Effect
from app.channels import payloads
from app.chat import render
from app.core.money import rupees
from app.models.menu import MenuItem
from app.models.whatsapp import WhatsAppAccount

NAME = "NOKVO Dine add items v1"
SLOT = "menu_picker"
SCREEN = "MENU"
SIZE = 8


def flow_json():
    data = {"heading": {"type": "string", "__example__": "Menu"}}
    children = [{"type": "TextHeading", "text": "${data.heading}"}]
    for n in range(SIZE):
        data[f"visible{n}"] = {"type": "boolean", "__example__": True}
        data[f"label{n}"] = {"type": "string", "__example__": "Butter Naan - Rs60"}
        children.append({"type": "Dropdown", "name": f"q{n}",
                         "label": f"${{data.label{n}}}", "visible": f"${{data.visible{n}}}",
                         "data-source": [{"id": str(q), "title": str(q)} for q in range(11)]})
    children.append({"type": "Footer", "label": "Add items", "on-click-action": {
        "name": "complete", "payload": {f"q{n}": f"${{form.q{n}}}" for n in range(SIZE)}
    }})
    return {"version": "7.0", "screens": [{"id": SCREEN, "title": "Add items", "terminal": True,
        "success": True, "data": data, "layout": {"type": "SingleColumnLayout", "children": [
            {"type": "Form", "name": "menu", "init-values": {f"q{n}": "0" for n in range(SIZE)},
             "children": children}
        ]}}]}


async def offer(db, restaurant, diner, page=0):
    from app.chat.navigation import _put_slot, _session

    if not batch.enabled(restaurant.id):
        return None
    account = (await db.execute(select(WhatsAppAccount).where(
        WhatsAppAccount.restaurant_id == restaurant.id))).scalar_one_or_none()
    if account is None or not account.menu_flow_id:
        return None
    items = list((await db.execute(select(MenuItem).where(
        MenuItem.restaurant_id == restaurant.id, MenuItem.available.is_(True)
    ).order_by(MenuItem.category_id, MenuItem.sort_order, MenuItem.id))).scalars())
    if not items:
        return None
    pages = (len(items) + SIZE - 1) // SIZE
    page = max(0, min(page, pages - 1))
    visible = items[page * SIZE:(page + 1) * SIZE]
    data, slots = {"heading": f"{restaurant.name} - Menu {page + 1}/{pages}"}, {}
    for n in range(SIZE):
        item = visible[n] if n < len(visible) else None
        data[f"visible{n}"] = item is not None
        data[f"label{n}"] = f"{item.name} - {rupees(item.price_paise)}" if item else "-"
        if item:
            slots[f"q{n}"] = item.id
    token = secrets.token_urlsafe(24)
    session = await _session(db, restaurant.id, diner)
    _put_slot(session, SLOT, {"flow_token": token, "slots": slots, "page": page})
    _put_slot(session, "menu", {"page": page})
    await db.commit()
    replies = [payloads.flow("", flow_id=account.menu_flow_id, flow_token=token,
        cta="Add items", body=f"{restaurant.name} - choose items and quantities",
        screen=SCREEN, data=data, draft=False)]
    if pages > 1:
        buttons = []
        if page:
            buttons.append({"id": f"more:page:{page - 1}", "title": "Previous page"})
        if page + 1 < pages:
            buttons.append({"id": f"more:page:{page + 1}", "title": "Next page"})
        buttons.append({"id": "checkout", "title": "Checkout"})
        replies.append(payloads.buttons("", f"Menu page {page + 1} of {pages}", buttons))
    return replies


async def submitted(db, restaurant, diner, response, stored):
    from app.chat.navigation import _put_slot, _session, addition_summary, CustomizeFlow
    from app.chat.checkout import resume

    requests = []
    for slot, identifier in stored["slots"].items():
        try:
            quantity = int(str(response.get(slot, "0")))
        except (TypeError, ValueError):
            quantity = -1
        if not 0 <= quantity <= 10:
            return [payloads.text("", "That quantity isn't valid. Nothing was added.")]
        if not quantity:
            continue
        item = await db.get(MenuItem, identifier)
        if item is None or item.restaurant_id != restaurant.id or not item.available:
            return [payloads.text("", "One of those items is no longer available. Nothing was added.")]
        requests.append({"item_reference": item.name, "quantity": quantity, "modifier_text": ""})
    if not requests:
        return [await addition_summary(db, restaurant, diner)]
    session = await _session(db, restaurant.id, diner)
    _put_slot(session, batch.SLOT, {"items": requests, "selections": {},
        "expires_at": (datetime.now(UTC) + timedelta(minutes=20)).isoformat()})
    await db.commit()
    outcome = await batch.apply_pending(db, restaurant.id, diner)
    if outcome.effect is Effect.needs_options:
        account = (await db.execute(select(WhatsAppAccount).where(
            WhatsAppAccount.restaurant_id == restaurant.id))).scalar_one_or_none()
        outcome.needs_options_quantity = outcome.command.quantity
        return await CustomizeFlow(db).from_outcome(account, restaurant, diner, outcome)
    if outcome.effect is Effect.mutated:
        return await resume(db, restaurant, diner) or [await addition_summary(db, restaurant, diner)]
    return [payloads.text("", outcome.message)]
