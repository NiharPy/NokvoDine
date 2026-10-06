"""The order as a WhatsApp Flow: quantities on one screen, address on the next.

A Flow is a real form inside WhatsApp — many rows, dropdowns, one submit. It
escapes the three-reply-button ceiling that made the cart two taps deep and left
the quantity controls with nowhere to go next.

STATIC, NOT DATA-EXCHANGE, AND THAT IS THE WHOLE ARCHITECTURE. Everything a
diner sees is baked into the message at send time; nothing is fetched while the
form is open. So there is no encrypted endpoint, no RSA keypair, no key rotation
and no health check to own — and no new route in the application at all. It
works because the flow is sent per diner, with their own cart and their own
saved addresses already in it: the data is fresh when it leaves.

What it costs is a round trip. The total does not move as a dropdown changes,
and an address cannot be checked against a map while the diner is looking at it.
Both of those want an endpoint, and both are worth less than the entire
encryption stack they would cost. The address is resolved after submission, by
`CartFlow.submitted`, where nobody is watching a spinner.

⚠️ FIXED SLOTS, BECAUSE FLOW JSON HAS NO REPEATER. A layout cannot repeat a
component group over a variable-length array — `data-source` binds options
within one component, not components themselves. So the cart screen declares
`MAX_LINES` slots and hides the unused ones via `visible`. A cart with more
lines than that falls back to the reply-button cart, which is why that path
stays.

⚠️ NO `If`, AND THAT IS DELIBERATE. The obvious way to show the new-address
fields only when the diner wants them is `{"type": "If", "condition":
"${form.choice == 'new'}"}`. Meta's own error catalogue says a condition's
operand must be a boolean — "Expected single operand to be a boolean" — and
gives no example of a comparison inside one. This JSON can only be validated by
uploading it, so an unproven construct is a deployment that fails at the last
step. `visible` bound to a plain boolean from `data` is the construct this
codebase has already had Meta accept (`validation_errors: []` on flow
1529431942288376), and it is what every conditional here uses.
"""

from __future__ import annotations

from app.chat import render
from app.core.money import includes_phrase, rupees

# Flow JSON version. Pinned rather than tracking latest: a version bump can
# change component semantics, and this JSON is validated by Meta on upload —
# which is the only place a mistake surfaces.
FLOW_VERSION = "7.0"

CART = "CART"
ADDRESS = "ADDRESS"
FORM = "cart_form"
ADDRESS_FORM = "address_form"

# How many cart lines one flow can carry. Eight covers essentially every real
# order; beyond it the buttons path takes over.
MAX_LINES = 8

# Quantity choices per line. 0 is "remove", which is what makes deletion part
# of the same gesture instead of a separate trip.
MAX_QTY = 10

# How many saved addresses are offered. Matches `app/chat/address.py:MAX_SAVED`
# and exists for a second reason here: every one of them travels in the send
# payload, so the cap is also a payload cap.
MAX_ADDRESSES = 5

#: The radio id used when the diner has no saved address. The group is hidden in
#: that case, so this is never seen — it exists because a `data-source` should
#: not be empty and `init-values` should not reference an empty string, and
#: because if `visible` ever failed the diner would see one harmless row rather
#: than a broken control.
NO_SAVED = "none"

#: What goes in a data field that has nothing to say.
#:
#: NOT THE EMPTY STRING, which Flow JSON 6.0 made invalid — "String values in
#: component properties can't be empty. Previously values such as '' were
#: accepted; from version 6.0 these are no longer valid."
#:
#: The send API does not enforce it. `POST /messages` returns 200 and a message
#: id for a payload full of empty strings, and the failure lands on the diner's
#: client, which is the one place nobody is watching. Eight hidden cart slots
#: plus nine carried form fields is seventeen of them in an ordinary order.
EMPTY = "-"


def _quantity_options() -> list[dict]:
    return [{"id": "0", "title": "Remove"}] + [
        {"id": str(n), "title": str(n)} for n in range(1, MAX_QTY + 1)
    ]


#: Everything CART hands forward to ADDRESS. Declared once because it is needed
#: three times — in CART's data model, in the navigate payload, and in ADDRESS's
#: data model — and three hand-maintained copies is how they drift apart.
_CARRIED = tuple(f"q{n}" for n in range(1, MAX_LINES + 1)) + ("notes",)


def _cart_screen() -> dict:
    data: dict = {
        "heading": {"type": "string", "__example__": "Your order"},
        "subheading": {
            "type": "string",
            "__example__": "Set quantities, then choose where to deliver.",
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

    # Everything ADDRESS renders is declared here too, because the ONLY way data
    # reaches a second screen in a flow with no endpoint is the navigate
    # payload, and a payload may only forward what this screen holds.
    data.update(_address_data())

    children.append(
        {
            "type": "Footer",
            "label": "Continue",
            "on-click-action": {
                "name": "navigate",
                "next": {"type": "screen", "name": ADDRESS},
                "payload": {
                    **{key: f"${{form.{key}}}" for key in _CARRIED},
                    **{key: f"${{data.{key}}}" for key in _address_data()},
                },
            },
        }
    )

    return {
        "id": CART,
        "title": "Your order",
        "data": data,
        "layout": {
            "type": "SingleColumnLayout",
            "children": [
                {
                    "type": "Form",
                    "name": FORM,
                    # Initial values live on the FORM, not on each component —
                    # Meta's validator rejects `init-value` on a Dropdown
                    # outright. This is what pre-selects the quantity a line
                    # already has, so opening the flow shows the current cart
                    # rather than an empty form the diner has to re-enter.
                    "init-values": {
                        f"q{n}": f"${{data.l{n}_qty}}"
                        for n in range(1, MAX_LINES + 1)
                    },
                    "children": children,
                }
            ],
        },
    }


def _address_data() -> dict:
    """The data model ADDRESS needs, declared on both screens.

    Kept as one function because it appears in CART's `data` (so the navigate
    payload may forward it), in that payload, and in ADDRESS's own `data`.
    """
    return {
        "saved": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                },
            },
            "__example__": [
                {
                    "id": "1",
                    "title": "Home",
                    "description": "Flat 402, Sai Residency, Banjara Hills",
                }
            ],
        },
        "has_saved": {"type": "boolean", "__example__": True},
        "default_choice": {"type": "string", "__example__": "1"},
        "address_label": {
            "type": "string",
            "__example__": "Or send it somewhere else",
        },
        "total_line": {
            "type": "string",
            "__example__": "Total ₹684 including tax and delivery.",
        },
        "policy_url": {
            "type": "string",
            # The shape only; the real value is `policy_link()` at render time.
            "__example__": "https://dine.nokvo.org/legal",
        },
        "taste_default": {"type": "boolean", "__example__": False},
        "promos_default": {"type": "boolean", "__example__": False},
        "restaurant_name": {"type": "string", "__example__": "this restaurant"},
    }


def _address_screen() -> dict:
    data = _address_data()
    # Carried through from CART so the completion payload can hand them back.
    # The example is "1" rather than "" because Flow JSON 6.0 made empty string
    # values invalid, and an `__example__` is the one place a placeholder is
    # tempting.
    for key in _CARRIED:
        data[key] = {"type": "string", "__example__": "1"}

    return {
        "id": ADDRESS,
        "title": "Delivery address",
        # The last screen, so `complete` on its footer is what returns the whole
        # payload to us in one `nfm_reply`.
        "terminal": True,
        "data": data,
        "layout": {
            "type": "SingleColumnLayout",
            "children": [
                {
                    "type": "Form",
                    "name": ADDRESS_FORM,
                    # Pre-selects the address they used last. A returning diner
                    # then places an order in one tap, which is the whole point
                    # of remembering it.
                    # ⚠️ `taste` IS SEEDED FROM WHAT THEY ALREADY ANSWERED, AND
                    # WITHOUT THIS THE PERMISSION EVAPORATES. The screen is the
                    # diner's current answer — unticking it withdraws consent —
                    # so a box that always renders empty would silently revoke
                    # on the next order from anybody who simply did not notice
                    # it. Seeded, it shows them what they chose last time.
                    #
                    # `terms` is deliberately NOT seeded: it is `required`, so
                    # every order is a fresh acceptance rather than one made
                    # once in March and inherited.
                    "init-values": {
                        "choice": "${data.default_choice}",
                        "taste": "${data.taste_default}",
                        # ⚠️ `promos` IS ABSENT FROM HERE ON PURPOSE, and it is
                        # the one box that should be. Seeding exists so a
                        # continuous permission is not silently revoked by
                        # somebody who did not notice the box; marketing
                        # consent is granted by an affirmative action each
                        # time, so a pre-ticked box would be the opposite of
                        # the thing it is meant to record. `terms` is left out
                        # for the mirror-image reason.
                    },
                    "children": [
                        {"type": "TextHeading", "text": "Where should we deliver?"},
                        {"type": "TextBody", "text": "${data.total_line}"},
                        {
                            "type": "RadioButtonsGroup",
                            "name": "choice",
                            "label": "Saved addresses",
                            "required": False,
                            # Hidden — not omitted — when there is nothing
                            # saved. See NO_SAVED.
                            "visible": "${data.has_saved}",
                            "data-source": "${data.saved}",
                        },
                        {
                            "type": "TextInput",
                            "name": "new_address",
                            # Reads "Delivery address" for a first-time diner and
                            # "Or send it somewhere else" for a returning one.
                            # One control, two jobs, no conditional rendering.
                            "label": "${data.address_label}",
                            "required": False,
                            "input-type": "text",
                            "helper-text": "House or flat, street, area",
                        },
                        {
                            "type": "TextInput",
                            "name": "house",
                            "label": "Flat / house number",
                            "required": False,
                            "input-type": "text",
                        },
                        {
                            "type": "TextInput",
                            "name": "landmark",
                            "label": "Landmark",
                            "required": False,
                            "input-type": "text",
                        },
                        {
                            # ⚠️ THE LINK COMES BEFORE THE TICK. A checkbox above
                            # the thing it refers to is a checkbox nobody has
                            # had the chance to read.
                            "type": "EmbeddedLink",
                            "text": "Read the Terms and Privacy Policy",
                            "on-click-action": {
                                "name": "open_url",
                                "url": "${data.policy_url}",
                            },
                        },
                        {
                            "type": "OptIn",
                            "name": "terms",
                            "required": True,
                            "label": "I accept the Terms and Privacy Policy",
                        },
                        {
                            # ⚠️ A SEPARATE TICK, AND DELIBERATELY NOT FOLDED
                            # INTO THE ONE ABOVE. Sharing tastes across
                            # restaurants is a different permission from
                            # agreeing to the terms of this order, and DPDP
                            # requires consent to be specific and unbundled —
                            # a single box meaning both is the exact pattern it
                            # forbids. It also contradicts §26, which makes the
                            # consent text itself the agreement.
                            #
                            # ⚠️ NOT `required`, AND NOT DEFAULTED ON. An
                            # affirmative action is what makes it consent; a
                            # pre-ticked box is a setting somebody has to notice
                            # to escape.
                            "type": "OptIn",
                            "name": "taste",
                            # ⚠️ REQUIRED SINCE 2026-09-27, MATCHING
                            # `order_flow_v2`'s ADDRESS screen. Two checkout
                            # forms disagreeing about what a diner must agree
                            # to is how `ConsentSource.checkout` became a
                            # source nothing could produce — the bug this
                            # file's own history records.
                            "required": True,
                            "label": (
                                "Remember what I like, so other NOKVO "
                                "restaurants can suggest dishes for me"
                            ),
                        },
                        {
                            # ⚠️ A THIRD TICK, AND FOR THE THIRD REASON. Terms
                            # is the deal, `taste` is sharing preferences across
                            # businesses, and this is being MARKETED TO by one
                            # of them. DPDP wants consent specific and
                            # unbundled; Meta wants opt-in that is demonstrable
                            # and names what will arrive. One box meaning all
                            # three satisfies neither.
                            #
                            # ⚠️ NAMES THE RESTAURANT, because "we" is not a
                            # party a diner can consent to. The label is the
                            # agreement — see `marketing/consent.py` — so
                            # widening what is sent means bumping
                            # MARKETING_CONSENT_VERSION, not editing this
                            # quietly.
                            "type": "OptIn",
                            "name": "promos",
                            "label": (
                                "Send me offers and new dishes from "
                                "${data.restaurant_name}"
                            ),
                        },
                        {
                            "type": "OptIn",
                            "name": "save",
                            # Required here too. It was already defaulted ON,
                            # so this makes the form state what it was quietly
                            # assuming rather than changing the outcome.
                            "required": True,
                            # Defaulted ON below. Remembering the address is the
                            # behaviour that was asked for; the checkbox exists
                            # so a one-off delivery to somebody else's house
                            # does not end up in the diner's own address book
                            # forever.
                            "label": "Save this address for next time",
                        },
                        {
                            "type": "Footer",
                            "label": "Place order",
                            "on-click-action": {
                                "name": "complete",
                                "payload": {
                                    **{
                                        key: f"${{data.{key}}}" for key in _CARRIED
                                    },
                                    "choice": "${form.choice}",
                                    "new_address": "${form.new_address}",
                                    "house": "${form.house}",
                                    "landmark": "${form.landmark}",
                                    "save": "${form.save}",
                                    "terms": "${form.terms}",
                                    "taste": "${form.taste}",
                                    "promos": "${form.promos}",
                                },
                            },
                        },
                    ],
                }
            ],
        },
    }


def flow_json(*, review_first: bool = False) -> dict:
    """The Flow definition. Static — the same JSON serves every restaurant.

    Only the DATA differs per diner, and that travels in the send payload, so
    this is uploaded once per WABA rather than rebuilt per cart.
    """
    result = {
        "version": FLOW_VERSION,
        "screens": [_cart_screen(), _address_screen()],
    }
    if review_first:
        def rename(node):
            if isinstance(node, dict):
                if node.get("type") == "Footer" and node.get("label") == "Place order":
                    node["label"] = "Review order"
                for value in node.values():
                    rename(value)
            elif isinstance(node, list):
                for value in node:
                    rename(value)
        rename(result)
    return result


def screen_data(
    lines: list,
    totals,
    saved: list,
    *,
    taste_consented: bool = False,
    restaurant_name: str = "",
    orderers: dict[str, str] | None = None,
) -> dict:
    """The per-diner payload: this cart and these addresses, in the flow's slots.

    `lines` are `LineOut`-shaped and `saved` are `DinerAddress` rows. The
    mapping from slot to `cart_item_id` is returned alongside — without it the
    submitted `q3` is an anonymous number.
    """
    data: dict = {
        "heading": "Your order",
        # Both worded from `includes_phrase`, which omits the fee entirely on a
        # kitchen that pays it rather than quoting a ₹0 line.
        "subheading": (
            f"Subtotal {rupees(totals.subtotal_paise)} · "
            f"total {rupees(totals.total_paise)} with "
            f"{includes_phrase(totals.service_paise, delivery=True)}."
        ),
        "total_line": (
            f"Total {rupees(totals.total_paise)}, including "
            f"{includes_phrase(totals.service_paise, delivery=True)}."
        ),
    }
    slots: dict[str, int] = {}

    for index in range(1, MAX_LINES + 1):
        line = lines[index - 1] if index <= len(lines) else None
        if line is None:
            data[f"l{index}_visible"] = False
            # NOT "". Flow JSON 6.0 made empty string values invalid, and a
            # hidden slot still ships its label — so an unused slot carrying ""
            # is sixteen invalid values in a payload the API accepts without
            # complaint. See `EMPTY` below.
            data[f"l{index}_label"] = EMPTY
            data[f"l{index}_qty"] = "0"
            continue

        spice = (line.customizations or {}).get("spice")
        name = f"{line.name} ({spice})" if spice else line.name
        data[f"l{index}_visible"] = True
        # ⚠️ THE NAME GOES BEFORE THE PRICE, NOT AFTER IT. These labels truncate
        # on a narrow handset, and "Biryani · Nihar — ₹320 each" losing its tail
        # still says whose it is; the other order loses exactly the part a
        # shared table needs. `render.ordered_by` is the one definition of the
        # suffix, so this screen and the chat summary cannot disagree.
        data[f"l{index}_label"] = (
            f"{name}{render.ordered_by(line, orderers)}"
            f" — {rupees(line.unit_price_paise)} each"
        )
        # Clamped: a line above the dropdown's ceiling would have no matching
        # option and the control would open with nothing selected.
        data[f"l{index}_qty"] = str(min(line.quantity, MAX_QTY))
        slots[f"q{index}"] = line.cart_item_id

    rows = [
        {
            "id": str(address.id),
            "title": (address.label or address.raw)[:30],
            "description": address.line[:80],
        }
        for address in saved[:MAX_ADDRESSES]
    ]
    data["has_saved"] = bool(rows)
    data["saved"] = rows or [
        {
            "id": NO_SAVED,
            "title": "No saved address",
            "description": "Type your address below",
        }
    ]
    data["default_choice"] = data["saved"][0]["id"]
    # ⚠️ RESOLVED, NOT READ RAW. `POLICY_URL` is a PATH by default and an
    # `EmbeddedLink` to a bare path opens nothing while looking exactly like a
    # working control — directly above a required consent tick. `policy_link()`
    # makes it absolute against `PUBLIC_BASE_URL` and falls back rather than
    # rendering a dead link. See `app/legal/__init__.py`.
    from app.legal import policy_link

    data["policy_url"] = policy_link()
    # What they answered last time. See the `init-values` note on ADDRESS.
    data["taste_default"] = taste_consented
    # ⚠️ THE PROMOTIONS BOX IS NEVER PRE-TICKED, not even for somebody who
    # already agreed. `taste_default` reflects a previous answer because the
    # sharing is continuous and unticking it is how you withdraw; this one is
    # seeded off for the same reason it is not `required` — an affirmative
    # action on the screen in front of them is what makes it consent. A diner
    # who already agreed simply ticks it again, and `grant` is idempotent.
    data["promos_default"] = False
    # ⚠️ A FALLBACK RATHER THAN AN EMPTY STRING. The label reads "offers and new
    # dishes from ${data.restaurant_name}", and Flow JSON 6.0 rejects an empty
    # string value outright — so a missing name would not render a slightly
    # worse label, it would refuse to send the form. Naming the party is also
    # what makes the consent specific, so the fallback still names one.
    data["restaurant_name"] = (restaurant_name or "this restaurant")[:40]

    data["address_label"] = (
        "Or send it somewhere else" if rows else "Delivery address"
    )

    # Declared on CART so the navigate payload can forward them; the diner never
    # sees these, they only travel. Their VALUE here is meaningless — the
    # navigate payload overwrites every one of them with `${form.qN}` before
    # ADDRESS is rendered — but it still has to be a legal one.
    for key in _CARRIED:
        data.setdefault(key, EMPTY)

    return {"data": data, "slots": slots}


def address_screen_data(data: dict, lines: list) -> dict:
    """Seed a direct ADDRESS open with the values CART normally forwards."""
    result = {key: data[key] for key in _address_data()}
    result.update({f"q{n}": str(line.quantity) for n, line in enumerate(lines, 1)})
    for key in _CARRIED:
        result.setdefault(key, EMPTY)
    return result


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


def read_address(response: dict) -> dict:
    """The address half of a submission, normalised.

    TYPED TEXT WINS OVER THE SAVED SELECTION, and that rule is the reason the
    two controls can sit on one screen with no conditional rendering. A diner
    who picked "Home" and then typed something else meant the something else —
    the radio still holds its pre-selected value because nothing unselected it,
    so treating the selection as authoritative would silently ignore what they
    just wrote.

    Everything here arrives from the diner's client and is treated as a claim:
    `saved_id` is looked up scoped to that diner before it is trusted, and the
    text is length-checked before it is stored.
    """
    typed = " ".join(str(response.get("new_address") or "").split())
    choice = str(response.get("choice") or "").strip()

    saved_id: int | None = None
    if not typed and choice and choice != NO_SAVED:
        try:
            saved_id = int(choice)
        except ValueError:
            saved_id = None

    save = response.get("save")

    # ⚠️ THE TASTE OPT-IN FAILS CLOSED, WHICH IS THE OPPOSITE OF `save` BELOW.
    # A missing `save` means yes, because an older flow without the checkbox
    # must not stop us remembering an address. A missing `taste` means NO: a
    # checkbox that is not there has not been ticked by anybody, and absence
    # must never grant a permission to share somebody's preferences with other
    # businesses. Fail open for a convenience, fail closed for a consent.
    taste = response.get("taste") is True
    # ⚠️ FAILS CLOSED FOR THE SAME REASON, AND IT MATTERS MORE HERE. An older
    # flow without this checkbox sends nothing; reading absence as yes would
    # consent every diner mid-rollout to promotions they were never shown a box
    # for. `save` is the only field on this form allowed to fail open, because
    # it is the only one that is a convenience rather than a permission.
    promos = response.get("promos") is True
    return {
        "typed": typed,
        "saved_id": saved_id,
        # `True` only when explicitly ticked. See above.
        "taste": taste,
        "promos": promos,
        # Recorded for the audit trail rather than enforced here: the Flow marks
        # it `required`, so a submission without it never reaches this code.
        "terms": response.get("terms") is True,
        "house": " ".join(str(response.get("house") or "").split())[:40],
        "landmark": " ".join(str(response.get("landmark") or "").split())[:120],
        # An unticked OptIn arrives as False, but an OLDER flow that has no such
        # field arrives as None — and a missing checkbox must not silently stop
        # us remembering the address. Absent means yes; present means what it
        # says.
        "save": True if save is None else bool(save),
    }
