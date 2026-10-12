"""The dine-in order, taken entirely inside one WhatsApp Flow (§191).

⚠️ **THIS IS WHAT MAKES DINE-IN DIFFERENT FROM DELIVERY AND COLLECTION, AND
§190 GOT IT WRONG.** That entry routed a table scan into the ordinary
conversational path — greeting, type or tap to add, a cart summary in chat, then
a checkout form. For a diner sitting at a table with friends that is the wrong
shape: they are not conducting a conversation, they are reading a menu. So the
whole order happens in the Flow — browse, add, review, place — and the chat
carries only the scan that opens it and the payment link that follows.

⚠️ **THREE SCREENS, LINEAR, NO LOOPS, AND EVERY COMPONENT ALREADY PROVEN.**
`SECTIONS` lists what the kitchen cooks, `ITEMS` lists the dishes in the one the
table picked, `CART` reviews the round and places it. Nothing navigates backwards and nothing navigates to itself, because
Meta refuses both: `INVALID_NAVIGATE_ACTION_NEXT_SCREEN_NAME` ("Same screen
navigation is not allowed") and §119's rule that an entry screen may have no
incoming edges in `routing_model`.

⚠️ **THOSE TWO REFUSALS ARE REAL AND THE WORDS "NO LOOPS" OVERSTATED THEM, WHICH
COST §202 A PRODUCT DECISION.** Both cited errors are about a specific edge —
one to the same screen, one INTO an entry screen. Neither says anything about a
cycle among screens that are not the entry, and `order_flow_v3` built a
drill-down nobody can walk back up on the strength of the broader reading. §203
measured it: `flows probe`, `errors=0`, 2026-10-09 — **Meta accepts a cycle
among non-root screens.** Nothing about THIS flow changes; a table orders in one
pass by design. The lesson is about the sentence, not the shape. Every transition is a `data_exchange`, so the
endpoint names the next screen — the same trick §119 made v3 use to avoid an
`If`. ⚠️ **That does NOT make `routing_model` empty**, which this file believed
and Meta refused: see `flow_json`, and §194.

⚠️ **THE MENU IS TWO SCREENS SINCE §221: SECTIONS, THEN ITEMS.** It used to be
one `CheckboxGroup` over every available dish, and that is what the sentence
here used to defend — "a diner picking from two categories needs no second
visit". The cost it did not mention was `MAX_DISHES = 40` on the WHOLE menu: an
ordinary full dine-in menu tripped `menu_too_large`, and the table silently got
the conversational path instead of the form. Splitting it moves the cap to one
section, which real menus clear.

⚠️ **AND THE THING THE FLAT SCREEN BOUGHT IS PAID FOR BY ROUNDS, NOT LOST.** The
graph is linear — Meta allows one root and refuses an edge into it — so one pass
orders from one section. For a table that is not a limitation but the shape of
the meal: starters are a round, mains are the next, and the Flow is offered
again each time one is placed. §190 charges the dine-in fee ONCE PER SITTING, so
a second round costs the kitchen nothing. A delivery order cannot do that, which
is why `order_flow_v3` carries the same restriction as a real one.

⚠️ **PHOTOGRAPHS TRAVEL AS BASE64, NOT AS URLS.** Flow JSON 5.0 added images to
list components; Meta does not fetch them, it renders bytes carried inline, and
6.0 capped those at 100KB. `menu_items.image_thumb_b64` holds a pre-built one
per dish because a Flows endpoint request times out after ten seconds and this
screen shows a dozen dishes — see `app/core/storage.py:thumbnail_b64`.
"""

from __future__ import annotations

import logging
import secrets

from app.channels import payloads
from app.chat.flow_publish import (
    known_draft,
    no_flow_key,
    published_flow,
)
from app.core.config import settings
from app.core.money import rupees
from app.models.order import FulfilmentMode

log = logging.getLogger("nokvo.chat.table_flow")

#: ⚠️ THE NAME IS THE VERSION, as it is for every other flow here. A published
#: flow can be edited back to DRAFT but not edited in place while live, so
#: replacing one means a new name — see `app/onboarding/meta.py`.
#: Bumped for: the menu becoming two screens — SECTIONS, then ITEMS (§221).
NAME = "NOKVO Dine table v2"
FLOW_VERSION = "7.0"

#: Where this flow's state lives on `DinerSession.pending_flow`. Its own slot
#: rather than v2's or v3's, because the endpoint dispatches on which slot is
#: populated (`app/api/flows.py`) and a seated diner is in THIS form.
SLOT = "table"

#: ⚠️ **TWO SCREENS WHERE THERE WAS ONE, MIRRORING `order_flow_v3` (§221).**
#: `SECTIONS` lists what the kitchen cooks; `ITEMS` lists the dishes in the one
#: the table picked. The flat screen it replaces is described below.
SECTIONS = "SECTIONS"
ITEMS = "ITEMS"
CART = "CART"

#: Fixed quantity slots on the review screen, for `flow.py:MAX_LINES`' reason:
#: Flow JSON has no repeater, so a form field needs a name at build time. The
#: picker screens need no such cap — a list component's `data-source` is
#: dynamic.
MAX_LINES = 10
MAX_QTY = 10

#: Sections the `SECTIONS` screen will list. `order_flow_v3.MAX_SECTIONS`'
#: figure and its reasoning: a radio bound to a dynamic `data-source` has no
#: structural limit, so what is left is a judgement about a list somebody has
#: to read on a phone.
MAX_SECTIONS = 24

#: Dishes one `ITEMS` screen will carry, which is ONE SECTION's worth.
#:
#: ⚠️ **THIS REPLACES A CAP ON THE WHOLE MENU, AND THAT IS THE POINT OF §221.**
#: `MAX_DISHES = 40` counted every available dish, so an ordinary full dine-in
#: menu tripped `menu_too_large` and the table got the conversational path
#: instead of the form — silently, because falling back is correct behaviour.
#: A section with more than 30 dishes in it is rare, and the refusal is now
#: about one screen rather than the whole kitchen.
MAX_DISHES_PER_SECTION = 30

#: Base64 of dish photographs one ITEMS reply will carry, for one section.
#: `order_flow_v3.THUMB_BUDGET_B64_BYTES`' figure and its reasoning — a
#: self-imposed ceiling, because the Flows endpoint has ten seconds to answer
#: and sixty 100KB thumbnails is a reply measured in megabytes.
THUMB_BUDGET_B64_BYTES = 1024 * 1024

#: Flow JSON 6.0 rejects an empty string in a component property. The repo's
#: sentinel, reused.
EMPTY = "-"

#: A real 48×48 JPEG, 473 bytes, base64'd — the `image` in the ITEMS screen's
#: `__example__`.
#:
#: ⚠️ **A DECODABLE IMAGE, NOT A PLACEHOLDER, AND NOT NOTHING.** This example
#: used to omit `image` entirely, reasoning that "a one-character placeholder is
#: not a decodable image and Flow JSON 6.0 refuses an empty string". Both halves
#: of that were true and the conclusion was still wrong: the third option is a
#: small VALID image, and it is the only one that makes Meta's Builder preview
#: render the menu the way a diner will see it. An example with no image previews
#: as a list of bare titles, which is indistinguishable from the images being
#: broken — the exact thing a rehearsal on a handset is supposed to rule out.
#:
#: ⚠️ **A LITERAL, NOT GENERATED AT IMPORT.** Encoding it with Pillow on the fly
#: would make `flow_json()` vary with the Pillow version, and §191 pins flow JSON
#: by SHA-256 digest precisely so a silent change to a published form is caught.
#: Never sent to a diner — `menu_data` only ever emits real dish thumbnails.
EXAMPLE_IMAGE = (
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAA4KCw0LCQ4NDA0QDw4RFiQXFhQUFiwgIRokNC43"
    "NjMuMjI6QVNGOj1OPjIySGJJTlZYXV5dOEVmbWVabFNbXVn/2wBDAQ8QEBYTFioXFypZOzI7"
    "WVlZWVlZWVlZWVlZWVlZWVlZWVlZWVlZWVlZWVlZWVlZWVlZWVlZWVlZWVlZWVlZWVn/wAAR"
    "CAAwADADASIAAhEBAxEB/8QAGQABAQEAAwAAAAAAAAAAAAAABQAEAQID/8QAIBAAAgICAgMB"
    "AQAAAAAAAAAAAQIAAwQRIUESMVFhgf/EABcBAQEBAQAAAAAAAAAAAAAAAAADBQL/xAAbEQEB"
    "AAIDAQAAAAAAAAAAAAAAAQIRAxITMf/aAAwDAQACEQMRAD8A3SlN+HiKyCy0b36WY7Wt0xrW"
    "7jaozD6BuTVWKNtWwH0iNgAAADQHUoT9AMollYaMhapfFhzodw2FJdu9Sh7UU+mIEbAAAAGg"
    "OoJUwW5GPADAmNwnyKUpQmoPlIEyXVfW9xiEZjBsqwj7qFMPrwiWFkq1Yrc6ZeBvuGyhSzZ6"
    "UHTJuRfFXOv3mctl3sNGw/wAQn0rflZK0oQDuw8ADr9hMpQ7xx0//9k="
)


def enabled(restaurant_id: int) -> bool:
    """Whether this deployment sends the dine-in form at all.

    ⚠️ **NO PILOT LIST, AND READING ONE HERE MADE THE DOCUMENTED SWITCH A
    PLACEBO (§223).** Every other gated feature copies the same two-part test —
    a deployment switch AND `ordering_pilot_restaurant_ids` — because none of
    them has a per-tenant gate of its own. Dine-in does: `restaurants.
    dine_in_enabled`, the column `app/dine_in/enable.py` exists to write and
    `_seat_from_scan` checks before it will even recognise a table code. Asking
    the pilot list as well means a restaurant can be switched on by the one
    command built to switch it on, pass every check that command reports, and
    still silently get the conversational path.

    Measured in production on 2026-10-11: the list held `[1]`, a restaurant id
    that does not exist — the only tenant is 15 — so `offer` returned
    `not_enabled` for the one kitchen doing table service, and `flows status`
    showed a PUBLISHED `NOKVO Dine table v2` that nothing could send. The list
    had gone stale because it is shared with six features that each want a
    different answer, which is the second argument for not consulting it here:
    the only way to let one tenant order at a table was to also give them fast
    checkout, batch ordering and diner payments — and `payments.enabled`'s own
    warning is that switching it on makes every new order invisible to the
    kitchen until it is paid for.

    `restaurant_id` is kept in the signature. The caller has it, every sibling
    `enabled()` takes it, and a per-tenant refusal belongs here if one is ever
    needed again.
    """
    return settings.ordering_table_flow_enabled


def flow_json() -> dict:
    """The three screens, as Meta validates them.

    ⚠️ **`routing_model` DECLARES EVERY EDGE EVEN THOUGH NOTHING NAVIGATES.**
    This file used to say the opposite — that the model describes only STATIC
    navigation, so a flow whose every transition is `data_exchange` could leave
    it empty — and Meta refused the upload for it:

        INVALID_ROUTING_MODEL / FLOW_JSON_ERROR
        "Following screens are not connected with the rest of the screens:
         [CART]. All screens should be connected."

    The model is the SCREEN GRAPH, not a list of `navigate` actions. An endpoint
    that returns `CART` still needs the edge declared, exactly as
    `order_flow_v2` has always declared `{ADDRESS: [CONFIRM], CONFIRM: []}` for
    two screens joined by `data_exchange` — a published flow in this repository
    disproving the comment that used to be here.

    ⚠️ **AND `SECTIONS` IS STILL A LEGAL ENTRY SCREEN**, which is what the old
    comment was really protecting. §119's refusal is about an entry screen with
    INCOMING edges; `SECTIONS` has none, because every edge declared here points
    away from it. Same shape as v2's `ADDRESS`.
    """
    dish_item = {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "title": {"type": "string"},
            "description": {"type": "string"},
            # Carried in `__example__` below as a real JPEG — see EXAMPLE_IMAGE.
            # Meta's changelog confirms the property: "maximum image size for
            # list components (Checkbox Group, Radio Buttons Group, Dropdown)",
            # which is the 100KB `storage.THUMB_MAX_B64_BYTES` is sized against.
            "image": {"type": "string"},
        },
    }

    quantities: dict = {}
    rows: list[dict] = []
    for index in range(1, MAX_LINES + 1):
        quantities[f"l{index}_visible"] = {"type": "boolean", "__example__": False}
        quantities[f"l{index}_label"] = {"type": "string", "__example__": EMPTY}
        quantities[f"l{index}_qty"] = {"type": "string", "__example__": "0"}
        rows.append(
            {
                "type": "Dropdown",
                "name": f"q{index}",
                "label": f"${{data.l{index}_label}}",
                "visible": f"${{data.l{index}_visible}}",
                "data-source": [
                    {"id": str(q), "title": str(q)} for q in range(MAX_QTY + 1)
                ],
            }
        )

    return {
        "version": FLOW_VERSION,
        "data_api_version": "3.0",
        # ⚠️ **SECTIONS IS THE ROOT AND NOTHING POINTS BACK AT IT.** §119's
        # refusal is about an entry screen with INCOMING edges; every edge here
        # points away. §203 measured that Meta accepts a cycle among non-root
        # screens, so an "another section" edge is POSSIBLE — it is simply not
        # what a round is. See the module docstring.
        "routing_model": {SECTIONS: [ITEMS], ITEMS: [CART], CART: []},
        "screens": [
            {
                "id": SECTIONS,
                "title": "Menu",
                "terminal": False,
                "data": {
                    "heading": {
                        "type": "string",
                        "__example__": "Bawarchi · Table 7",
                    },
                    "note": {
                        "type": "string",
                        "__example__": "Everyone at your table adds to one order.",
                    },
                    "sections": {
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
                            {"id": "1", "title": "Biryani", "description": "6 dishes"}
                        ],
                    },
                },
                "layout": {
                    "type": "SingleColumnLayout",
                    "children": [
                        {"type": "TextHeading", "text": "${data.heading}"},
                        {"type": "TextBody", "text": "${data.note}"},
                        {
                            "type": "Form",
                            "name": "sections",
                            "children": [
                                {
                                    # ⚠️ A RADIO, NOT A `NavigationList`, AND
                                    # `order_flow_v3` gives the ground: "this
                                    # codebase does not build on Flow constructs
                                    # it has not proven". A radio plus a footer
                                    # is one tap more and has rendered in
                                    # production on this WABA.
                                    "type": "RadioButtonsGroup",
                                    "name": "section",
                                    "label": "What would you like?",
                                    # ⚠️ **`required` HERE AND NOT ON THE DISH
                                    # PICKER.** Every kitchen that can open this
                                    # form has at least one section — `offer`
                                    # checks — so the question is constant
                                    # across tenants and Meta can hold the diner
                                    # to it. There is also no screen to answer
                                    # an empty submission with: SECTIONS is the
                                    # root, and nothing may navigate back to it.
                                    "required": True,
                                    "data-source": "${data.sections}",
                                },
                                {
                                    "type": "Footer",
                                    "label": "See the dishes",
                                    "on-click-action": {
                                        "name": "data_exchange",
                                        "payload": {"section": "${form.section}"},
                                    },
                                },
                            ],
                        },
                    ],
                },
            },
            {
                "id": ITEMS,
                "title": "Dishes",
                "terminal": False,
                "data": {
                    "heading": {"type": "string", "__example__": "Biryani"},
                    "note": {
                        "type": "string",
                        "__example__": "Tap what you'd like — you can set quantities next.",
                    },
                    "review_label": {
                        "type": "string",
                        "__example__": "Review order",
                    },
                    "dishes": {
                        "type": "array",
                        "items": dish_item,
                        "__example__": [
                            {
                                "id": "1",
                                "title": "Chicken Biryani",
                                "description": "₹320",
                                "image": EXAMPLE_IMAGE,
                            }
                        ],
                    },
                },
                "layout": {
                    "type": "SingleColumnLayout",
                    "children": [
                        {"type": "TextHeading", "text": "${data.heading}"},
                        {"type": "TextBody", "text": "${data.note}"},
                        {
                            "type": "Form",
                            "name": "items",
                            "children": [
                                {
                                    "type": "CheckboxGroup",
                                    "name": "picked",
                                    "label": "Tap what you'd like",
                                    "data-source": "${data.dishes}",
                                    # ⚠️ NEVER `required`. A diner who opened a
                                    # section and changed their mind still has
                                    # to be able to reach the cart — the round
                                    # may already hold what somebody else at the
                                    # table added.
                                    "required": False,
                                },
                                {
                                    "type": "Footer",
                                    # Data, so the label can say how much is
                                    # already in the round — see `items_data`.
                                    "label": "${data.review_label}",
                                    "on-click-action": {
                                        "name": "data_exchange",
                                        "payload": {"picked": "${form.picked}"},
                                    },
                                },
                            ],
                        },
                    ],
                },
            },
            {
                "id": CART,
                "title": "Your order",
                "terminal": True,
                "success": True,
                "data": {
                    "heading": {"type": "string", "__example__": "Table 7"},
                    "total_line": {
                        "type": "string",
                        "__example__": "Total ₹462, including tax",
                    },
                    "pay_label": {"type": "string", "__example__": "Pay ₹462"},
                    **quantities,
                },
                "layout": {
                    "type": "SingleColumnLayout",
                    "children": [
                        {"type": "TextHeading", "text": "${data.heading}"},
                        {
                            "type": "Form",
                            "name": "order",
                            "init-values": {
                                f"q{n}": f"${{data.l{n}_qty}}"
                                for n in range(1, MAX_LINES + 1)
                            },
                            "children": [
                                *rows,
                                {"type": "TextBody", "text": "${data.total_line}"},
                                {
                                    "type": "Footer",
                                    # ⚠️ THE LABEL NAMES THE AMOUNT, because a
                                    # button that takes money must say what it
                                    # will charge — the rule §103 wrote for v2's
                                    # footer, which is why this slot is data.
                                    #
                                    # ⚠️ **AND SINCE §205 IT TAKES NO MONEY, SO
                                    # IT NO LONGER SAYS "Pay".** A round goes to
                                    # the kitchen and the table settles once, at
                                    # the end, when staff hit Settle. A button
                                    # promising to charge ₹462 and then charging
                                    # nothing is the worse half of the old
                                    # wording: the diner waits for a payment
                                    # page that never comes. The slot stays
                                    # DATA because the amount is still worth
                                    # naming — it is what is being added to the
                                    # table's bill.
                                    "label": "${data.pay_label}",
                                    # ⚠️ **`complete`, NOT `data_exchange`, AND
                                    # THAT IS NOT A STYLE CHOICE.** v2's confirm
                                    # footer made the same call for the reason
                                    # written beside it: the order is placed by
                                    # the ordinary `nfm_reply` path, "which
                                    # already carries every duplicate-order
                                    # guard". Placing it from inside an endpoint
                                    # exchange would be a second placement route
                                    # with none of those guards, reachable by a
                                    # redelivered request.
                                    "on-click-action": {
                                        "name": "complete",
                                        "payload": {
                                            f"q{n}": f"${{form.q{n}}}"
                                            for n in range(1, MAX_LINES + 1)
                                        },
                                    },
                                },
                            ],
                        },
                    ],
                },
            },
        ],
    }


def sections_data(restaurant, table_label: str, sections: list) -> dict:
    """What the SECTIONS screen shows: the kitchen's own sections, its order.

    `sections` is `(id, title, dish_count)` — `order_flow_v3.menu_sections`'
    shape, and this loads no dish for the same reason: the counts come from one
    grouped query and the dishes arrive a screen later.

    ⚠️ **THE HEADING STILL NAMES THE TABLE**, which is the one thing this screen
    says that v3's does not. A diner who scanned a sticker needs to see that the
    form knows which table they are at before they start adding to a bill
    somebody else is also adding to.
    """
    return {
        # ⚠️ NEVER AN EMPTY STRING — Flow JSON 6.0 refuses one in a component
        # property, and a heading bound to "" finds that out on a handset.
        "heading": f"{getattr(restaurant, 'name', None) or 'Menu'} · {table_label}",
        "note": "Everyone at your table adds to one order.",
        "sections": [
            {
                "id": str(section_id),
                "title": title[:60],
                "description": f"{count} dish" if count == 1 else f"{count} dishes",
            }
            for section_id, title, count in sections
        ],
    }


def items_data(section_title: str, dishes: list, *, in_cart: int = 0) -> dict:
    """What the ITEMS screen shows: one section's dishes, with photographs.

    `dishes` are `MenuItem` rows. A dish with no thumbnail simply carries no
    `image` key — the row still sells food, and Meta refuses an empty string.

    ⚠️ **PICTURES ARE DROPPED, NEVER DISHES.** `THUMB_BUDGET_B64_BYTES` is a
    transfer budget, and the house direction when one runs out is already
    written in `storage.thumbnail_b64`: "a menu row without a picture still
    sells food, and a Flow that Meta refuses sells none".

    ⚠️ **AND NOTHING IS PRE-TICKED.** A tick means "add one", so pre-ticking
    what the round already holds would add every one of those dishes a second
    time — and on a shared table that round may be somebody else's picks.
    """
    budget = THUMB_BUDGET_B64_BYTES
    options = []
    for dish in dishes:
        option = {
            "id": str(dish.id),
            "title": dish.name[:60],
            "description": rupees(dish.price_paise),
        }
        thumb = dish.image_thumb_b64
        if thumb and len(thumb) <= budget:
            option["image"] = thumb
            budget -= len(thumb)
        options.append(option)

    return {
        "heading": (section_title or "Dishes")[:60],
        # ⚠️ THE COUNT IS THE TABLE'S, NOT THIS DINER'S. One cart serves the
        # sitting (§190), so "3 already in your order" may be three dishes
        # somebody across the table tapped — and a diner who is not told that
        # reads the review screen as though the form had invented them.
        "note": (
            f"Tap what you'd like. {in_cart} already on this table's round."
            if in_cart
            else "Tap what you'd like — you can set quantities next."
        ),
        "dishes": options,
        "review_label": (
            f"Review order · {in_cart} item{'' if in_cart == 1 else 's'}"
            if in_cart
            else "Review order"
        ),
    }


def cart_data(
    table_label: str,
    lines: list,
    totals,
    orderers=None,
    *,
    running_tab: bool = True,
) -> tuple[dict, dict]:
    """The review screen, and the slot→line map its quantities submit under.

    The map is what turns a submitted `q3` back into a cart line —
    `flow.py:screen_data` makes the same argument: "without it the submitted
    `q3` is an anonymous number".
    """
    from app.chat import render

    data: dict = {
        "heading": f"{table_label} — your table's order",
        "total_line": (
            f"Total {rupees(totals.total_paise)}, including tax"
            if totals.tax_paise
            else f"Total {rupees(totals.total_paise)}"
        ),
        # ⚠️ NOT "Pay" SINCE §205 — see the footer's note. With the running tab
        # off this label is still the truth for a round that IS paid for
        # individually, so the wording has to be honest in both worlds: it names
        # the amount and what happens, and promises no payment page.
        "pay_label": (
            f"Send to the kitchen · {rupees(totals.total_paise)}"
            if running_tab
            else f"Pay {rupees(totals.total_paise)}"
        ),
    }
    slots: dict[str, int] = {}
    for index in range(1, MAX_LINES + 1):
        line = lines[index - 1] if index <= len(lines) else None
        data[f"l{index}_visible"] = line is not None
        if line is None:
            data[f"l{index}_label"] = EMPTY
            data[f"l{index}_qty"] = "0"
            continue
        # The name rides the label, as it does on every other surface — one
        # definition in `render.ordered_by`, so a table reads the same thing
        # wherever it looks.
        data[f"l{index}_label"] = (
            f"{line.name}{render.ordered_by(line, orderers)}"
            f" — {rupees(line.unit_price_paise)} each"
        )
        data[f"l{index}_qty"] = str(min(line.quantity, MAX_QTY))
        slots[f"q{index}"] = line.cart_item_id
    return data, slots


async def sections_for(db, restaurant_id: int) -> list[tuple[int, str, int]]:
    """`(category_id, title, dish_count)` for every section that has a dish.

    ⚠️ **`order_flow_v3`'s QUERY, REUSED RATHER THAN RETYPED (§221).** It already
    answers exactly this question, with the two rules that matter written beside
    it: a section whose every dish sold out is not listed — an `ITEMS` screen
    behind an empty `data-source` is one of §44's refusals — and photographs
    reorder nothing, because a menu rearranged around which dishes somebody got
    round to photographing is a different menu from the one the kitchen wrote.

    ⚠️ **THE IMPORT IS LAZY BECAUSE THE DEPENDENCY RUNS THE OTHER WAY.**
    `order_flow_v3` imports THIS module at module level — it shares
    `EXAMPLE_IMAGE` — so a module-level import here is a cycle. Same shape as
    every other deferred import in this file.
    """
    from app.chat.order_flow_v3 import menu_sections

    return (await menu_sections(db, restaurant_id))[:MAX_SECTIONS]


async def dishes_in(db, restaurant_id: int, category_id: int) -> list:
    """One section's available dishes, in the kitchen's order.

    Scoped by restaurant as well as by category: the id arrives in a form
    submission, and a category belonging to another tenant must return nothing
    rather than that tenant's menu. `order_flow_v3.section_dishes` already holds
    that rule — see `sections_for` for why the import is deferred.
    """
    from app.chat.order_flow_v3 import section_dishes

    return (await section_dishes(db, restaurant_id, category_id))[
        :MAX_DISHES_PER_SECTION
    ]


async def offer(db, account, restaurant, diner: str, table_label: str):
    """The dine-in order form, or None to fall back to the chat path.

    ⚠️ **EVERY `return None` IS LOGGED, for §68's reason and v3's.** "Why did
    the table get a menu list instead of the form" has to be answerable, and
    four silent returns is exactly how that became unanswerable the first time.
    Falling back to the conversational path is correct behaviour; falling back
    for a reason nobody can name is not.
    """
    from app.chat.navigation import _flow_skipped, _put_slot, _session

    if not enabled(restaurant.id):
        _flow_skipped("table_flow", "not_enabled", restaurant.id)
        return None
    if not getattr(account, "table_flow_id", None):
        _flow_skipped("table_flow", "not_provisioned", restaurant.id)
        return None
    # ⚠️ **A DRAFT RENDERS FOR NOBODY, SO DECLINE AND LET THE LADDER RUN
    # (§228).** `activate()` provisions every flow and `ensure_order_flow` never
    # publishes, so a newly onboarded restaurant has seven DRAFTS. Sending one
    # anyway succeeds — accepted response, message id — and shows the diner a
    # form that does nothing, which is the one failure §103's ladder cannot
    # route around. Silence here is NOT a draft: an unrecorded status declines
    # nothing, because every account predates the column.
    if known_draft(account, "table_flow_id"):
        _flow_skipped("table_flow", "draft", restaurant.id)
        return None
    # ⚠️ **§231: NO KEY MEANS NOTHING CAN DECRYPT THE EXCHANGE.** Meta encrypts
    # with whatever public key the SENDING NUMBER holds; with none the send is
    # accepted, the diner taps, and our endpoint cannot read the request. A
    # succeeding send is the one thing the ladder cannot route around.
    if no_flow_key(account):
        _flow_skipped("table_flow", "no_key", restaurant.id)
        return None

    sections = await sections_for(db, restaurant.id)
    if not sections:
        # ⚠️ A `data-source` BOUND TO AN EMPTY ARRAY behind a visible component
        # is one of the refusals §44 records. A kitchen with nothing available
        # has nothing to put on this screen anyway — and `menu_sections` joins
        # on available dishes, so this is also true of a kitchen whose every
        # dish sold out.
        _flow_skipped("table_flow", "no_dishes", restaurant.id)
        return None

    # ⚠️ **`menu_too_large` IS GONE, AND ITS ABSENCE IS THE POINT OF §221.** The
    # old check refused the whole form when the menu held more than 40 available
    # dishes, which an ordinary full dine-in menu does — so the commonest real
    # tenant silently got the conversational path. The cap now applies to one
    # section at a time, inside `dishes_in`, where exceeding it costs the tail
    # of one category rather than the form. A section with 30+ dishes in it is
    # rare; a MENU with 40+ is not.

    session = await _session(db, restaurant.id, diner)
    token = secrets.token_urlsafe(24)
    # One token column, three forms now. The SLOT is what says which is open —
    # see `app/api/flows.py`, and v3's note on why a diner is never in two.
    session.flow_v2_token = token
    _put_slot(
        session,
        SLOT,
        {
            "flow_token": token,
            "screen": SECTIONS,
            "slots": {},
            "table": table_label,
            # The flow object this message was sent against. A flow message
            # lives in the chat forever and embeds its id, so a tap months later
            # must be distinguishable from a bug — §120.
            "flow_id": str(account.table_flow_id),
        },
    )
    await db.commit()

    return payloads.flow(
        "",
        flow_id=account.table_flow_id,
        flow_token=token,
        cta="See the menu",
        body=f"{restaurant.name} — order from {table_label}",
        screen=SECTIONS,
        data={},
        # ⚠️ NO BAKED DATA, for v3's reason: a `data_exchange` open carries none
        # and the endpoint answers with it. Sending both renders the stale copy
        # first and then replaces it.
        live=True,
        # ⚠️ **THIS TENANT'S FLOW, NOT THE DEPLOYMENT'S (§226).** The setting is
        # the fallback for an account whose status nobody has observed; it used
        # to be the whole answer, and a Flow belongs to a WABA. Every flow is
        # born DRAFT, so with the flag true a newly onboarded restaurant had its
        # form refused at the wire — `app/chat/flow_publish.py`.
        draft=not published_flow(
            account, "table_flow_id",
            default=settings.ordering_table_flow_published,
        ),
    )


async def exchange(db, account, session, request) -> dict:
    """Answer one screen exchange: open the menu, review the cart, or place it.

    ⚠️ **THE ENDPOINT IS THE ROUTING, which is what lets this flow have no
    static edges at all.** `INIT` opens SECTIONS; SECTIONS' submission answers
    with the dishes in the chosen section; ITEMS' submission adds the ticked
    dishes and answers with CART; CART's submission sets quantities, places the
    round and completes. No screen navigates to another, so none of them can
    stop being a legal entry screen.

    ⚠️ **THE SECTION ID IS NOT TRUSTED (§221).** It arrives in a form submission
    and is scoped by restaurant in `dishes_in`, so a category belonging to
    another tenant answers with no dishes rather than with that tenant's menu.
    An unreadable one falls back to the sections screen, which is always true.
    """
    from app.cart.service import CartService
    from app.chat.navigation import CartNavigation, _put_slot, _slot
    from app.dine_in import sittings

    stored = _slot(session, SLOT) or {}
    table_label = str(stored.get("table") or "your table")
    diner = session.diner_wa_id
    restaurant_id = account.restaurant_id

    from app.models.restaurant import Restaurant

    restaurant = await db.get(Restaurant, restaurant_id)

    async def _open_sections() -> dict:
        """The root screen, which is the honest answer to anything unexpected."""
        return {
            "screen": SECTIONS,
            "data": sections_data(
                restaurant, table_label, await sections_for(db, restaurant_id)
            ),
        }

    if request.action == "INIT" or request.screen is None:
        return await _open_sections()

    if request.screen == SECTIONS:
        raw_section = request.data.get("section")
        try:
            category_id = int(str(raw_section))
        except (TypeError, ValueError):
            # ⚠️ NOT AN ERROR SCREEN. `required: True` means Meta should never
            # send this, so an unreadable id is a flow definition that has moved
            # on or a replayed request — and re-opening the sections is both
            # recoverable and true.
            log.warning("table flow: unreadable section %r", raw_section)
            return await _open_sections()

        dishes = await dishes_in(db, restaurant_id, category_id)
        if not dishes:
            # A section that sold out between the send and the tap, or one
            # belonging to another tenant. Either way there is nothing to show
            # and `data-source` may not be an empty array behind a visible
            # component — §44.
            log.info(
                "table flow: section %s has nothing available for restaurant %s",
                category_id, restaurant_id,
            )
            return await _open_sections()

        title = next(
            (t for sid, t, _ in await sections_for(db, restaurant_id)
             if sid == category_id),
            "Dishes",
        )
        lines, _ = await CartNavigation(db)._view(restaurant_id, diner)  # noqa: SLF001
        _put_slot(session, SLOT, {**stored, "screen": ITEMS, "section": category_id})
        await db.commit()
        return {
            "screen": ITEMS,
            "data": items_data(title, dishes, in_cart=len(lines)),
        }

    if request.screen == ITEMS:
        picked = request.data.get("picked") or []
        carts = CartService(db)
        for raw in picked if isinstance(picked, list) else [picked]:
            try:
                dish_id = int(str(raw))
            except (TypeError, ValueError):
                continue
            try:
                # ⚠️ **QUANTITY ONE, AND THE REVIEW SCREEN IS WHERE IT CHANGES.**
                # A checkbox says "I want this", not "how many" — asking both on
                # one control is the overloaded screen Meta's own guidance warns
                # against, and the dropdowns on CART already answer it.
                await carts.add_item(restaurant_id, diner, dish_id, 1)
            except Exception:  # noqa: BLE001 — one dish must not lose the round
                # A dish that sold out between the send and the tap, or one whose
                # options this screen cannot ask about. The others still land,
                # and the review screen is the diner's own check on what did.
                log.exception("could not add dish %s from the table flow", dish_id)

        lines, totals = await CartNavigation(db)._view(restaurant_id, diner)  # noqa: SLF001
        orderers = await sittings.labels_at(db, restaurant_id, diner)
        # §230: the kitchen's own term, not the deployment's. `cart_data` is a
        # pure render function and cannot read a column, so it is asked here —
        # `exchange` holds only the id, hence the load.
        from app.models.restaurant import Restaurant

        kitchen = await db.get(Restaurant, restaurant_id)
        data, slots = cart_data(
            table_label, lines[:MAX_LINES], totals, orderers,
            running_tab=bool(kitchen is None or kitchen.dine_in_running_tab),
        )
        _put_slot(session, SLOT, {**stored, "screen": CART, "slots": slots})
        await db.commit()
        return {"screen": CART, "data": data}

    # ⚠️ CART NEVER REACHES HERE. Its footer is `complete`, so the quantities
    # arrive as an `nfm_reply` and `submitted` below places the round.
    #
    # A screen this build does not know is a flow definition that has moved on.
    # Answering with the sections is the honest recovery: it is always true.
    return await _open_sections()


async def submitted(db, restaurant, diner: str, response: dict, session) -> list[dict]:
    """The CART screen's `complete`: set the quantities, place the round.

    ⚠️ **THE TOKEN IS CLEARED BEFORE ANYTHING IS PLACED**, which is what stops
    a redelivered submission ordering twice. `order_flow_v2.submitted` and
    `CartFlow.submitted` both clear before the mutation rather than after, and
    for this flow it matters more: the whole table shares the cart, so a double
    placement would charge one diner for a round their friends are still
    adding to.
    """
    from app.cart.service import CartService
    from app.chat.navigation import CartNavigation, _drop_slot, _slot

    pending = _slot(session, SLOT)
    session.flow_v2_token = None
    _drop_slot(session, SLOT)
    await db.commit()

    if not pending:
        # Replayed, or from a form we no longer remember sending. The cart is
        # still the honest answer — it is what the table actually has.
        log.warning("table flow submission with no pending state")
        return await CartNavigation(db).summary(restaurant.id, diner)

    carts = CartService(db)
    slots = {str(k): int(v) for k, v in (pending.get("slots") or {}).items()}
    for name, cart_item_id in slots.items():
        raw = response.get(name)
        if raw is None:
            continue
        try:
            quantity = int(str(raw))
        except (TypeError, ValueError):
            continue
        try:
            if quantity <= 0:
                # ⚠️ ZERO IS A REMOVAL, which is the only way this form can
                # take something OFF the order — there is no delete control, and
                # a dropdown that offers 0 and then ignores it is a diner being
                # told their tap did not register.
                await carts.remove_item(restaurant.id, diner, cart_item_id)
            else:
                await carts.update_item_quantity(
                    restaurant.id, diner, cart_item_id, quantity
                )
        except Exception:  # noqa: BLE001 — one line must not lose the round
            log.exception("could not set quantity for line %s", cart_item_id)

    cart = await carts.get_cart(restaurant.id, diner)
    if cart is None or not cart.items:
        # Everything was set to zero. Nothing to place, and saying so beats
        # placing an empty order or failing silently.
        return await CartNavigation(db).summary(restaurant.id, diner)

    # ⚠️ **THE ORDINARY PLACEMENT PATH, ADDRESSLESS.** `place(address=None)` has
    # been safe since it was written — "two of the three placement paths never
    # ask for an address" — and it is what carries the payment handoff, the
    # admission checks, the portion reservation and the outbox event. A dine-in
    # round must not get a private copy of any of that.
    return await CartNavigation(db).place(restaurant, diner, None)
