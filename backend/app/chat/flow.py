"""The cart as a WhatsApp Flow.

A Flow is a real form inside WhatsApp: many rows, dropdowns, one submit. It
escapes the three-reply-button ceiling that made the cart two taps deep and
left the quantity controls with nowhere to go next. The whole cart becomes one
screen — set every quantity, remove by choosing 0, submit once.

STATIC, NOT DATA-EXCHANGE. The cart is baked into the message at send time
rather than fetched by a Flow Endpoint, so there is no encrypted endpoint, no
RSA keypair and no key rotation to own yet. That works because we send the flow
*per diner with their own cart in it* — the data is fresh when it leaves.

What it costs: the total does not update as a dropdown changes, because there is
no server round-trip mid-flow. Unit prices are shown per row and the real total
is confirmed on submit. Moving to dynamic later changes where the data comes
from, not the Flow JSON or the reply handling.

⚠️ FIXED SLOTS, BECAUSE FLOW JSON HAS NO REPEATER. A layout cannot repeat a
component group over a variable-length array — `data-source` binds options
within one component, not components themselves. So the screen declares
`MAX_LINES` slots and hides the unused ones via `visible`. A cart with more
lines than that falls back to the reply-button cart, which is why that path
stays.
"""

from __future__ import annotations

from app.core.money import rupees

# Flow JSON version. Pinned rather than tracking latest: a version bump can
# change component semantics, and this JSON is validated by Meta on upload —
# which is the only place a mistake surfaces.
FLOW_VERSION = "7.0"

SCREEN = "CART"
FORM = "cart_form"

# How many cart lines one flow can carry. Eight covers essentially every real
# order; beyond it the buttons path takes over.
MAX_LINES = 8

# Quantity choices per line. 0 is "remove", which is what makes deletion part
# of the same gesture instead of a separate trip.
MAX_QTY = 10


def _quantity_options() -> list[dict]:
    return [{"id": "0", "title": "Remove"}] + [
        {"id": str(n), "title": str(n)} for n in range(1, MAX_QTY + 1)
    ]


def flow_json() -> dict:
    """The Flow definition. Static — the same JSON serves every restaurant.

    Only the DATA differs per diner, and that travels in the send payload, so
    this is uploaded once per WABA rather than rebuilt per cart.
    """
    data: dict = {
        "heading": {"type": "string", "__example__": "Your order"},
        "subheading": {
            "type": "string",
            "__example__": "Set quantities, then place your order.",
        },
    }
    children: list[dict] = [
        {"type": "TextHeading", "text": "${data.heading}"},
        {"type": "TextBody", "text": "${data.subheading}"},
    ]

    for n in range(1, MAX_LINES + 1):
        data[f"l{n}_visible"] = {"type": "boolean", "__example__": n == 1}
        data[f"l{n}_label"] = {
            "type": "string",
            "__example__": "Chicken 65 — ₹320 each",
        }
        data[f"l{n}_qty"] = {"type": "string", "__example__": "1"}
        children.append(
            {
                "type": "Dropdown",
                "name": f"q{n}",
                "label": f"${{data.l{n}_label}}",
                "required": False,
                # Hidden slots are declared but not rendered. The alternative —
                # generating a different Flow JSON per cart size — would mean a
                # separate published flow for every possible cart, which Meta
                # rate-limits and nobody could debug.
                "visible": f"${{data.l{n}_visible}}",
                "data-source": _quantity_options(),
            }
        )

    children.append(
        {
            "type": "TextInput",
            "name": "notes",
            "label": "Notes for the kitchen",
            "required": False,
            "input-type": "text",
        }
    )
    children.append(
        {
            "type": "Footer",
            "label": "Place order",
            "on-click-action": {
                "name": "complete",
                "payload": {
                    **{f"q{n}": f"${{form.q{n}}}" for n in range(1, MAX_LINES + 1)},
                    "notes": "${form.notes}",
                },
            },
        }
    )

    return {
        "version": FLOW_VERSION,
        "screens": [
            {
                "id": SCREEN,
                "title": "Your order",
                # Single screen, so it is also the last one. `complete` on the
                # footer is what returns the payload to us.
                "terminal": True,
                "data": data,
                "layout": {
                    "type": "SingleColumnLayout",
                    "children": [
                        {
                            "type": "Form",
                            "name": FORM,
                            # Initial values live on the FORM, not on each
                            # component — Meta's validator rejects `init-value`
                            # on a Dropdown outright. This is what pre-selects
                            # the quantity a line already has, so opening the
                            # flow shows the current cart rather than an empty
                            # form the diner has to re-enter.
                            "init-values": {
                                f"q{n}": f"${{data.l{n}_qty}}"
                                for n in range(1, MAX_LINES + 1)
                            },
                            "children": children,
                        }
                    ],
                },
            }
        ],
    }


def screen_data(lines: list, totals) -> dict:
    """The per-diner payload: this cart, in this flow's slots.

    `lines` are `LineOut`-shaped. Order is preserved, and the mapping from slot
    to `cart_item_id` is returned alongside — without it the submitted `q3` is
    an anonymous number.
    """
    data: dict = {
        "heading": "Your order",
        "subheading": (
            f"Subtotal {rupees(totals.subtotal_paise)} · "
            f"total {rupees(totals.total_paise)} with tax and delivery."
        ),
    }
    slots: dict[str, int] = {}

    for index in range(1, MAX_LINES + 1):
        line = lines[index - 1] if index <= len(lines) else None
        if line is None:
            data[f"l{index}_visible"] = False
            data[f"l{index}_label"] = ""
            data[f"l{index}_qty"] = "0"
            continue

        spice = (line.customizations or {}).get("spice")
        name = f"{line.name} ({spice})" if spice else line.name
        data[f"l{index}_visible"] = True
        data[f"l{index}_label"] = f"{name} — {rupees(line.unit_price_paise)} each"
        # Clamped: a line above the dropdown's ceiling would have no matching
        # option and the control would open with nothing selected.
        data[f"l{index}_qty"] = str(min(line.quantity, MAX_QTY))
        slots[f"q{index}"] = line.cart_item_id

    return {"data": data, "slots": slots}


def fits(lines: list) -> bool:
    """Whether this cart can be shown as a flow at all."""
    return 0 < len(lines) <= MAX_LINES


def read_response(response: dict, slots: dict[str, int]) -> dict[int, int]:
    """`{"q1": "2", "q2": "0"}` + slot map -> `{cart_item_id: quantity}`.

    Quantities from the diner's client are claims, exactly like a catalog
    order's prices: parsed defensively, clamped, and applied through
    `CartService` rather than written to the cart directly.
    """
    out: dict[int, int] = {}
    for key, cart_item_id in slots.items():
        raw = response.get(key)
        if raw is None:
            continue
        try:
            quantity = int(str(raw).strip())
        except (TypeError, ValueError):
            continue
        if 0 <= quantity <= MAX_QTY:
            out[cart_item_id] = quantity
    return out
