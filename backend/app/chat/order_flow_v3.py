"""One form for the whole order: options, quantities, address, confirmation.

⚠️ WHAT THIS SUPERSEDES, AND WHY THE OLD REASONING NO LONGER HOLDS.

`customize.py` explains at length why the questions a dish asks live in their
own flow: they are answered when a dish is ADDED, not when a cart is checked
out, "with its own lifecycle and a much higher change rate". That was right for
a flow with no endpoint, where every screen's data has to be baked into the
send and forwarded by hand from screen to screen.

It stops being right once the flow has an endpoint. With `data_api_version`
the SERVER picks the next screen and supplies its data, so a four-screen form
is not four times the payload — it is four small exchanges. The lifecycle
argument survives in a different form: this file changes when checkout changes,
and `customize.py` stays exactly where it is for the add-a-dish moment.

⚠️ NOTHING HERE IS A NEW CONSTRUCT. Every component is one already shipping:

  * the option pools are `customize.py`'s — `MAX_GROUPS` radios and
    `MAX_GROUPS` checkboxes, `visible` bound to plain booleans, because "a
    `RadioButtonsGroup` cannot become a `CheckboxGroup`" and binding
    cardinality to dynamic data is unproven;
  * the quantity dropdowns are `flow.py`'s, `visible` bound the same way;
  * the address and confirmation screens are `order_flow_v2`'s, reused
    verbatim rather than copied.

`If` conditions and dynamic `min/max-selected-items` are still refused. The
routing this needs — skip the options screen when nothing asks a question — is
done by CHOOSING THE ENTRY SCREEN AT SEND TIME and by the endpoint's own
`navigate` reply, both of which are proven. See README §110.

⚠️ AND IT IS NEVER AUTO-PUBLISHED, for the reason §103 gives: Meta cannot
update a published flow, so a mistake is permanent. Provisioned as a DRAFT,
which renders for anyone holding a role on the app. That is the rehearsal, and
it is the only one available.
"""

from __future__ import annotations

import logging

from dataclasses import dataclass

from sqlalchemy import func, select

from app.cart.service import CartService
from app.chat import customize as customizemod
from app.chat import flow as flowmod
from app.chat import order_flow_v2 as v2
from app.chat import render
from app.chat import table_flow
from app.chat.flow_publish import (
    known_draft,
    no_flow_key,
    published_flow,
)
from app.core.config import settings
from app.core.money import includes_phrase, rupees
from app.dine_in import sittings
from app.models.menu import MenuCategory, MenuItem
from app.models.menu_option import MAX_GROUPS
from app.models.order import FulfilmentMode
from app.models.whatsapp import WhatsAppAccount

log = logging.getLogger("nokvo.chat.order_flow_v3")

# ⚠️ "v3.1" — THE SAME DESIGN, A SECOND META OBJECT. The first one is
# PUBLISHED and therefore frozen, and its routing model made the design
# impossible to run: see `flow_json` below. A published flow can only be
# replaced, never corrected.
#: ⚠️ **THE NAME IS THE VERSION, AND BUMPING IT IS HOW A PUBLISHED FLOW
#: GETS REPLACED.** Meta cannot update a published flow, so changed JSON
#: needs a NEW OBJECT — and `_provision_order_flow_v2/v3` decide they
#: need one by noticing the stored id points at a flow carrying the
#: PREVIOUS name. Editing the JSON without bumping this ships a change
#: that can never reach a diner.
#:
#: Bumped for: consent ticks (§143), inherited from v2's ADDRESS screen.
#: Bumped again for: the COLLECT screen and `taste`/`save` becoming required.
#: Bumped again for: the MENU screen — the order now STARTS inside the form, so
#: the screen graph gained a root and every tenant needs the new object.
#: Bumped again for: that one screen becoming two — SECTIONS, then ITEMS.
#:
#: ⚠️ **BUMPED TO MINT A REPLACEMENT FOR A DRIFTED PUBLISHED OBJECT (§230).**
#: `diagnose flow-published` measured restaurant 15's live object against this
#: definition and reported "THE PUBLISHED JSON IS NOT WHAT THIS CODE BUILDS".
#: A published flow cannot be corrected in place — the edit that would fix it
#: returns it to DRAFT (§224) — so §225 refuses to adopt a drifted one and
#: leaves the column null, which costs the tenant this rung of the ladder. The
#: name IS the version: bumping it is how a replacement gets minted, and §229
#: publishes that replacement on its own.
NAME = "NOKVO Dine order v3.6"
SLOT = "order_v3"

FLOW_VERSION = v2.FLOW_VERSION
DATA_API_VERSION = v2.DATA_API_VERSION

#: ⚠️ THE ENTRY SCREEN, AND THE ONLY ROOT — see `flow_json`. The order used to
#: begin in the chat, two interactive lists deep, and arrive here already built.
#:
#: ⚠️ **TWO SCREENS SINCE §202, NOT ONE.** `SECTIONS` lists what the kitchen
#: cooks and `ITEMS` lists the dishes in the one they picked. A single screen
#: carrying every category at once was the §201 shape and it was long.
SECTIONS = "SECTIONS"
ITEMS = "ITEMS"
OPTIONS = "OPTIONS"
CART = "CART"
ADDRESS = v2.ADDRESS
#: ADDRESS with the address taken out — the consent half of that screen, for an
#: order nobody is delivering.
#:
#: ⚠️ **A SCREEN RATHER THAN A SKIP, BECAUSE THE TICKS LIVE ON ADDRESS.**
#: `terms` is `required` there and refused again in `v2.submitted` — "a consent
#: fails closed" — and `taste` sits beside it. Routing CART straight to CONFIRM
#: would have dropped a legally required acceptance on the floor for every
#: collection, which is the one thing this flow may not do quietly.
COLLECT = "COLLECT"
CONFIRM = v2.CONFIRM

EMPTY = v2.EMPTY

#: Cart lines the quantity screen can show. `flow.py`'s cap, for its reason:
#: hidden slots are declared but not rendered, and a per-cart-size flow would
#: be a separate published object for every possible cart.
MAX_LINES = flowmod.MAX_LINES

#: Sections the `SECTIONS` screen will list.
#:
#: ⚠️ **NO LONGER A STRUCTURAL CAP, AND THAT IS THE POINT OF §202.** §201 needed
#: one `CheckboxGroup` per category and Flow JSON has no repeater, so eight was
#: the number of components built at upload time — a ninth category simply did
#: not render, and the flow refused rather than show a menu with a section
#: missing. A radio bound to a dynamic `data-source` has no such limit; what is
#: left is a judgement about a list somebody has to read on a phone.
MAX_SECTIONS = 24

#: Dishes one `ITEMS` screen will carry, which is ONE SECTION's worth.
#:
#: ⚠️ **PER SECTION, WHERE §201's WAS PER MENU, AND THE DIFFERENCE IS WHETHER
#: THE FORM FIRES AT ALL.** 60 dishes across a whole menu is an ordinary full
#: menu, so the commonest real tenant tripped `menu_too_large` and fell back to
#: the category list — silently, because the fallback is correct behaviour. A
#: section with more than 30 dishes in it is rare, and the refusal is now about
#: one screen rather than the whole kitchen.
MAX_DISHES_PER_SECTION = 30

#: Base64 of dish photographs one ITEMS reply will carry, for one section.
#:
#: ⚠️ **A BUDGET FOR THE WHOLE SCREEN, NOT ONLY A CAP PER PICTURE.**
#: `storage.THUMB_MAX_B64_BYTES` bounds ONE thumbnail at Meta's documented
#: 100KB; sixty of those is a reply measured in megabytes, and the Flows
#: endpoint has ten seconds to answer. Nothing here claims a documented limit —
#: it is a self-imposed ceiling, in the spirit of `app/kyc/bank.py`: better a
#: stated budget than an invented rule.
THUMB_BUDGET_B64_BYTES = 1024 * 1024


def _sections_screen() -> dict:
    """What the kitchen cooks, one page, before any dish is shown.

    ⚠️ **§201 PUT THE WHOLE MENU ON ONE SCREEN AND THIS SPLITS IT IN TWO.** Eight
    `CheckboxGroup`s stacked down a phone is every dish the kitchen sells in one
    scroll; a diner who wants a biryani reads the breads, the starters and the
    desserts on the way past. So this page is the sections alone, and the dishes
    in the one they pick arrive on the next.

    ⚠️ **A `RadioButtonsGroup` BOUND TO DATA, NOT A `NavigationList`.** §191
    refused `NavigationList` and `ImageCarousel` on stated grounds — *"this
    codebase does not build on Flow constructs it has not proven"*, the same
    ground as §110's three refusals of `If` — and nothing has changed except
    that a drill-down would now obviously suit them. A radio plus a footer is
    two taps where a `NavigationList` row is one; it is also a construct that
    has rendered in production on this WABA.

    ⚠️ **`required: True`, UNLIKE EVERY OTHER PICKER IN THIS FILE.**
    `_options_screen` argues at length that requiredness must not be baked in:
    it is per-dish and the JSON is per-WABA. A section is neither — every
    restaurant that can open this form has at least one, which `_send` checks —
    so the question is constant across tenants and Meta can hold the diner to
    it. The server could not answer an empty submission with anything useful:
    there is no screen to go back to.

    ⚠️ **AND THE FULFILMENT RADIO MOVES HERE WITH IT**, because §183's argument
    is about the FIRST screen, not about a screen called MENU: the answer has to
    land before anything renders a total.
    """
    data: dict = {
        "heading": {"type": "string", "__example__": "Bawarchi"},
        "note": {
            "type": "string",
            "__example__": "What would you like to look at?",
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
        "sections_label": {"type": "string", "__example__": "Menu sections"},
        "mode_visible": {"type": "boolean", "__example__": True},
        "mode_label": {
            "type": "string",
            "__example__": (
                "Are you having it delivered, or collecting it yourself?"
            ),
        },
        "mode_options": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                },
            },
            "__example__": [
                {"id": render.DELIVERY, "title": "Delivery"},
                {"id": render.TAKEAWAY_MODE, "title": "Takeaway"},
            ],
        },
        # A radio's pre-selection, or `EMPTY` when there is none —
        # `customize._group_data`'s rule: "referencing an id no option carries
        # simply leaves the control unselected, which is exactly what no default
        # should look like".
        "mode_init": {"type": "string", "__example__": EMPTY},
        "next_label": {"type": "string", "__example__": "See the dishes"},
    }

    children: list[dict] = [
        {"type": "TextHeading", "text": "${data.heading}"},
        {"type": "TextBody", "text": "${data.note}"},
        {
            "type": "RadioButtonsGroup",
            "name": "section",
            "label": "${data.sections_label}",
            "required": True,
            "data-source": "${data.sections}",
        },
        {
            "type": "RadioButtonsGroup",
            "name": "mode",
            "label": "${data.mode_label}",
            # Never `required`: a kitchen offering one mode renders no radio at
            # all, and a required component nobody can see is a form nobody can
            # submit. `_choose_mode` refuses an answer the kitchen does not
            # offer, which is where that belongs.
            "required": False,
            "visible": "${data.mode_visible}",
            "data-source": "${data.mode_options}",
        },
        {
            "type": "Footer",
            "label": "${data.next_label}",
            "on-click-action": {
                "name": "data_exchange",
                "payload": {
                    "section": "${form.section}",
                    "mode": "${form.mode}",
                },
            },
        },
    ]

    return {
        "id": SECTIONS,
        "title": "Menu",
        "data": data,
        "layout": {
            "type": "SingleColumnLayout",
            "children": [
                {
                    "type": "Form",
                    "name": "sections",
                    "init-values": {"mode": "${data.mode_init}"},
                    "children": children,
                }
            ],
        },
    }


def _items_screen() -> dict:
    """The dishes in the section the diner picked, with their photographs.

    ⚠️ **ONE `CheckboxGroup` FOR THE WHOLE SCREEN, WHICH IS WHAT THE SPLIT BUYS.**
    §201 needed eight of them with `visible` bound to booleans because every
    category had to fit on one screen at upload time. One section per screen
    needs one component, so the count of categories stops being a property of
    the published JSON — see `MAX_SECTIONS`.

    ⚠️ **AND THE PHOTOGRAPH BUDGET NOW BUYS MORE PICTURES PER ROW.** The 1MB
    ceiling used to be shared by every dish on the menu; it is spent on one
    section, so a kitchen whose dishes are photographed gets them all rather
    than the first few in menu order.
    """
    dish_item = {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "title": {"type": "string"},
            "description": {"type": "string"},
            # Meta's changelog caps an image on a list component at 100KB, which
            # is what `storage.THUMB_MAX_B64_BYTES` is sized against. The example
            # is `table_flow`'s — SHARED rather than copied, because §195's
            # lesson (an example with no image previews as bare titles, which is
            # indistinguishable from the pictures being broken) is one lesson and
            # should not be learned twice.
            "image": {"type": "string"},
        },
    }

    data: dict = {
        "heading": {"type": "string", "__example__": "Biryani"},
        "note": {
            "type": "string",
            "__example__": "Tap what you'd like — you can set quantities next.",
        },
        "dishes": {
            "type": "array",
            "items": dish_item,
            "__example__": [
                {
                    "id": "1",
                    "title": "Chicken Biryani",
                    "description": "₹320",
                    "image": table_flow.EXAMPLE_IMAGE,
                }
            ],
        },
        "review_label": {"type": "string", "__example__": "Review order"},
    }

    children: list[dict] = [
        {"type": "TextHeading", "text": "${data.heading}"},
        {"type": "TextBody", "text": "${data.note}"},
        {
            "type": "CheckboxGroup",
            "name": "picked",
            "label": "${data.heading}",
            # ⚠️ NOT `required`, EVEN THOUGH AN EMPTY SUBMISSION IS USUALLY A
            # MISTAKE. A diner whose cart is already full reaches this screen
            # too and must be able to submit nothing and go straight to
            # reviewing. `_to_cart` says so when the cart turns out to be empty.
            "required": False,
            "data-source": "${data.dishes}",
        },
        {
            "type": "Footer",
            # ⚠️ THE LABEL COUNTS WHAT IS ALREADY IN THE ORDER, which is why it
            # is a data slot — `table_flow`'s pay button makes the same call for
            # the stronger version of the same reason.
            "label": "${data.review_label}",
            "on-click-action": {
                "name": "data_exchange",
                "payload": {"picked": "${form.picked}"},
            },
        },
    ]

    return {
        "id": ITEMS,
        "title": "Dishes",
        "data": data,
        "layout": {
            "type": "SingleColumnLayout",
            "children": [
                {"type": "Form", "name": "items", "children": children}
            ],
        },
    }


def sections_data(
    restaurant, sections: list, *, asks_mode: bool, mode: str, in_cart: int
) -> dict:
    """What the `SECTIONS` screen shows: the kitchen's own sections, its order.

    ⚠️ **THE NOTE SAYS WHAT IS ALREADY IN THE ORDER, BECAUSE NOBODY RETURNS
    HERE.** Meta allows one root and refuses a backwards edge, so a cart built by
    voice or in the chat opens on this page — and a page that said nothing about
    the three dishes in it would read as though the form had lost them.

    `sections` is `(id, title, dish_count)`, which is why this does not load a
    single dish: the counts come from one grouped query and the dishes arrive a
    screen later.
    """
    return {
        # ⚠️ NEVER AN EMPTY STRING. Flow JSON 6.0 refuses one in a component
        # property, and a heading bound to "" is the shape that finds that out
        # on a handset rather than at upload.
        "heading": getattr(restaurant, "name", None) or "Menu",
        "note": (
            f"What would you like to look at? {in_cart} already in your order."
            if in_cart
            else "What would you like to look at?"
        ),
        "sections": [
            {
                "id": str(section_id),
                "title": title[:60],
                "description": f"{count} dish" if count == 1 else f"{count} dishes",
            }
            for section_id, title, count in sections
        ],
        "sections_label": "Menu sections",
        "mode_visible": bool(asks_mode),
        # ⚠️ THE CHAT ASKS THIS IN THESE WORDS (`render.welcome`). One question
        # in two voices is how a diner starts wondering which one is the product.
        "mode_label": "Are you having it delivered, or collecting it yourself?",
        "mode_options": (
            [
                {"id": render.DELIVERY, "title": "Delivery"},
                {"id": render.TAKEAWAY_MODE, "title": "Takeaway"},
            ]
            if asks_mode
            # ⚠️ EMPTY ONLY WHERE THE COMPONENT IS HIDDEN. "A `data-source` bound
            # to an empty array behind a VISIBLE component is one of the refusals
            # §44 records" — `options_data` leaves its unused slots empty on
            # exactly this rule.
            else []
        ),
        "mode_init": mode or EMPTY,
        "next_label": "See the dishes",
    }


def items_data(section_title: str, dishes: list, *, in_cart: int) -> dict:
    """What the `ITEMS` screen shows: one section's dishes, with photographs.

    ⚠️ **NOTHING IS PRE-TICKED, AND A TICK MEANS "ADD ONE".** `table_flow`'s
    rule: a checkbox says "I want this", not "how many", and the quantity is the
    next screen's business. Pre-ticking what is already in the cart would add
    every one of those dishes a second time.
    """
    budget = THUMB_BUDGET_B64_BYTES
    rows = []
    for dish in dishes:
        option = {
            "id": str(dish.id),
            "title": dish.name[:60],
            "description": rupees(dish.price_paise),
        }
        # ⚠️ PICTURES ARE DROPPED, NEVER DISHES. The budget is a transfer
        # budget, and the house direction when one runs out is already written
        # in `storage.thumbnail_b64`: "a menu row without a picture still sells
        # food, and a Flow that Meta refuses sells none".
        thumb = dish.image_thumb_b64
        if thumb and len(thumb) <= budget:
            option["image"] = thumb
            budget -= len(thumb)
        rows.append(option)

    return {
        "heading": (section_title or "Dishes")[:60],
        "note": (
            f"Tap what you'd like. {in_cart} already in your order."
            if in_cart
            else "Tap what you'd like — you can set quantities next."
        ),
        "dishes": rows,
        "review_label": (
            f"Review order · {in_cart} item{'' if in_cart == 1 else 's'}"
            if in_cart
            else "Review order"
        ),
    }


async def menu_sections(db, restaurant_id: int) -> list[tuple[int, str, int]]:
    """`(category_id, title, dish_count)` for every section that has a dish.

    ⚠️ **COUNTS, NOT DISHES, AND THAT IS WHY THIS SCREEN IS CHEAP.** §201 loaded
    every available dish on the menu to build its one screen; the sections page
    needs a name and a number per row, which is one grouped query. The dishes
    arrive from `section_dishes` once somebody has picked.

    ⚠️ **A SECTION WITH NOTHING AVAILABLE IS NOT LISTED.** The join is on
    available dishes, so a category whose every dish sold out disappears rather
    than leading to an `ITEMS` screen with an empty `data-source` behind a
    visible component — one of §44's refusals.

    ⚠️ **AND PHOTOGRAPHS REORDER NOTHING** — `table_flow.dishes_for`'s rule, kept
    for the same reason: a menu rearranged around which dishes somebody got
    round to photographing is a different menu from the one the kitchen wrote.
    """
    rows = (
        await db.execute(
            select(
                MenuCategory.id,
                MenuCategory.title,
                func.count(MenuItem.id),
            )
            .join(MenuItem, MenuItem.category_id == MenuCategory.id)
            .where(
                MenuItem.restaurant_id == restaurant_id,
                MenuItem.available.is_(True),
            )
            .group_by(MenuCategory.id, MenuCategory.title, MenuCategory.sort_order)
            .order_by(MenuCategory.sort_order, MenuCategory.id)
            .limit(MAX_SECTIONS + 1)
        )
    ).all()
    return [(int(row[0]), str(row[1]), int(row[2])) for row in rows]


async def section_dishes(db, restaurant_id: int, category_id: int) -> list:
    """One section's available dishes, in the kitchen's order.

    Scoped by restaurant as well as by category: the id arrives in a form
    submission, and a category belonging to another tenant must return nothing
    rather than that tenant's menu.
    """
    return list(
        (
            await db.execute(
                select(MenuItem)
                .where(
                    MenuItem.restaurant_id == restaurant_id,
                    MenuItem.category_id == category_id,
                    MenuItem.available.is_(True),
                )
                .order_by(MenuItem.sort_order, MenuItem.id)
                .limit(MAX_DISHES_PER_SECTION + 1)
            )
        )
        .scalars()
        .all()
    )


def _options_screen() -> dict:
    """Every question the cart asks, across every dish, on one screen.

    ⚠️ ACROSS DISHES, NOT PER DISH — the difference from `customize.py`, and
    the only new idea in this file. A checkout form cannot open once per dish,
    so group *i* is labelled with the dish it belongs to ("Chicken Biryani —
    Spice") and the pool is filled from every line in the cart. `MAX_GROUPS`
    is 6, which covers any cart a diner is realistically holding; a cart whose
    questions overflow keeps the answers it already has and skips this screen,
    which is what `fits` decides.
    """
    data = customizemod._group_data()
    data["heading"] = {"type": "string", "__example__": "How would you like it?"}
    data["subheading"] = {
        "type": "string",
        "__example__": "Your picks are already selected — change what you like.",
    }
    children: list[dict] = [
        {"type": "TextHeading", "text": "${data.heading}"},
        {"type": "TextBody", "text": "${data.subheading}"},
    ]
    for n in range(1, MAX_GROUPS + 1):
        children.append({
            "type": "RadioButtonsGroup",
            "name": f"{customizemod.SINGLE}{n}",
            "label": f"${{data.g{n}_title}}",
            # Never `required` — `customize.py`'s rule, unchanged: requiredness
            # is per-dish, this JSON is per-WABA, and `price_options` enforces
            # it server-side and names the group it is asking about.
            "required": False,
            "visible": f"${{data.g{n}_single}}",
            "data-source": f"${{data.g{n}_options}}",
        })
        children.append({
            "type": "CheckboxGroup",
            "name": f"{customizemod.MULTI}{n}",
            "label": f"${{data.g{n}_title}}",
            "required": False,
            "visible": f"${{data.g{n}_multi}}",
            "data-source": f"${{data.g{n}_options}}",
        })

    payload = {name: f"${{form.{name}}}" for name in customizemod._slot_names()}
    children.append({
        "type": "Footer",
        "label": "Next: quantities",
        # `data_exchange`, not `navigate`. The server has to price the choices
        # before the next screen can show a total, and it is the only thing
        # that knows which slot was which group.
        "on-click-action": {"name": "data_exchange", "payload": payload},
    })
    return {
        "id": OPTIONS,
        "title": "Your choices",
        "data": data,
        "layout": {"type": "SingleColumnLayout", "children": [
            {"type": "Form", "name": "options", "children": children}
        ]},
    }


def _cart_screen() -> dict:
    """Quantities. `flow.py`'s dropdowns, minus the forwarded address data.

    The static flow declares everything ADDRESS renders on this screen too,
    "because the ONLY way data reaches a second screen in a flow with no
    endpoint is the navigate payload". This flow has an endpoint, so that
    entire duplication disappears.
    """
    data: dict = {
        "heading": {"type": "string", "__example__": "Your order"},
        "subheading": {"type": "string", "__example__": "Set quantities."},
        "total_line": {"type": "string", "__example__": "Total ₹420"},
    }
    children: list[dict] = [
        {"type": "TextHeading", "text": "${data.heading}"},
        {"type": "TextBody", "text": "${data.subheading}"},
    ]
    for n in range(1, MAX_LINES + 1):
        data[f"l{n}_visible"] = {"type": "boolean", "__example__": n == 1}
        data[f"l{n}_label"] = {"type": "string", "__example__": "Chicken 65 — ₹320 each"}
        data[f"l{n}_qty"] = {"type": "string", "__example__": "1"}
        children.append({
            "type": "Dropdown",
            "name": f"q{n}",
            "label": f"${{data.l{n}_label}}",
            "required": False,
            "visible": f"${{data.l{n}_visible}}",
            "data-source": flowmod._quantity_options(),
        })
    children.append({
        "type": "TextInput",
        "name": "notes",
        "label": "Notes for the kitchen",
        "required": False,
        "input-type": "text",
    })
    children.append({"type": "TextBody", "text": "${data.total_line}"})
    children.append({
        "type": "Footer",
        "label": "Next: address",
        "on-click-action": {
            "name": "data_exchange",
            "payload": {
                **{f"q{n}": f"${{form.q{n}}}" for n in range(1, MAX_LINES + 1)},
                "notes": "${form.notes}",
            },
        },
    })
    return {
        "id": CART,
        "title": "Your order",
        "data": data,
        "layout": {"type": "SingleColumnLayout", "children": [
            {"type": "Form", "name": "cart", "children": children}
        ]},
    }


def flow_json() -> dict:
    """The definition. Static — the same JSON serves every restaurant."""
    return {
        "version": FLOW_VERSION,
        "data_api_version": DATA_API_VERSION,
        # ⚠️ THE FIRST SCREEN MUST BE A ROOT, AND THIS IS WHAT THAT COSTS.
        #
        # Meta refuses an INIT reply naming a screen that has incoming edges:
        #
        #   The first screen -[CART] that was provided with response already
        #   have incoming nodes found in the routing model
        #
        # The first cut routed OPTIONS -> CART, which made CART unenterable —
        # and CART is exactly where a cart whose dishes ask nothing has to
        # open. "Choose the entry screen at send time", the idea that let this
        # flow avoid an `If` construct entirely, is only expressible when every
        # candidate entry is a root. One of them was not.
        #
        # So CART was the single root and the fork moved one screen later: the
        # endpoint sends CART -> OPTIONS when the cart asks questions and
        # CART -> ADDRESS when it does not. The conditional still lives in the
        # endpoint rather than in Flow JSON, which was the point.
        #
        # It reads better too. Quantities, then "how would you like it", then
        # where it goes — rather than being asked about spice before seeing
        # what is in the order.
        #
        # ⚠️ **AND THE ROOT IS NOW `SECTIONS`, WHICH COST CART ITS ENTRY AND IS
        # NOT A CHOICE.** The menu moved inside the form, so the chain
        # SECTIONS -> ITEMS -> CART is declared and CART therefore has an
        # incoming node — Meta will refuse it in an INIT reply from this day on.
        # There is no shape that keeps both: a second root reachable from the
        # chain is a contradiction, and any route BACK is a cycle, which §191
        # records Meta refusing ("nothing navigates backwards and nothing
        # navigates to itself").
        #
        # ⚠️ **SO A DINER ADDS FROM ONE SECTION PER OPENING OF THE FORM, AND
        # THAT IS §202's STATED COST — WHICH §203 HAS SINCE MEASURED AWAY.**
        # §201 put every category on one screen, so one submission could carry a
        # biryani, a naan and a Coke; this drill-down cannot return to the
        # section list, because the only screen that could be returned to is the
        # root. What makes it survivable is that re-opening works: `_send`
        # REUSES a live token, so the message in the chat opens the form again
        # at SECTIONS with the cart intact, and `_subheading` says so in as many
        # words.
        #
        # ⚠️ **AND THE REASON THAT IS STILL THE SHAPE IS NOW A CHOICE, NOT A
        # CONSTRAINT.** This comment used to say a route back "is a cycle, which
        # §191 records Meta refusing". §203 asked Meta directly — `flows probe`,
        # `errors=0` on 2026-10-09 — and **a cycle among non-root screens is
        # ACCEPTED**. What §191 actually established is narrower: same-screen
        # navigation is refused, and an ENTRY screen may have no incoming edges.
        # Neither of those forbids `ITEMS -> CART -> SECTIONS_AGAIN -> ITEMS`.
        #
        # So a second copy of the section list, reached from the cart, is
        # buildable and is what removes the cost. It is not built here because
        # that is a new published object and a new screen, not because anything
        # refuses it.
        #
        # A diner who built their cart in the chat or by voice also opens here
        # rather than on their order. `sections_data` answers that in the only
        # place it can be answered: the note says what is already in the order,
        # so the page reads as "add more, or review" rather than as a form that
        # lost their dishes.
        # ⚠️ EVERY EDGE DECLARED, OR META REFUSES AT UPLOAD. v2's own note on
        # this structure: "a screen reachable in the layout but absent here
        # fails at UPLOAD rather than on a phone". COLLECT is reachable from
        # both CART and OPTIONS for the same reason ADDRESS is — a takeaway
        # cart may or may not ask a question about a dish.
        "routing_model": {
            SECTIONS: [ITEMS],
            ITEMS: [CART],
            CART: [OPTIONS, ADDRESS, COLLECT],
            OPTIONS: [ADDRESS, COLLECT],
            ADDRESS: [CONFIRM],
            COLLECT: [CONFIRM],
            CONFIRM: [],
        },
        "screens": [
            _sections_screen(),
            _items_screen(),
            _cart_screen(),
            _options_screen(),
            v2._address_screen(),
            _collect_screen(),
            v2._confirm_screen(),
        ],
    }


def _collect_screen() -> dict:
    """The consent half of ADDRESS, with nothing about an address on it.

    ⚠️ **`save` IS ABSENT, NOT OPTIONAL.** It reads "Save this address for next
    time" and there is no address — a tick that cannot mean anything is worse
    than one that is merely unticked, and it would be the only required box on
    the platform a diner could honestly refuse on the grounds that it makes no
    sense.

    ⚠️ AND `promos` IS STILL THE ONE OPTIONAL TICK, for the reason
    `order_flow_v2._address_screen` sets out at length: marketing consent
    conditioned on getting dinner is not consent, and it is the WhatsApp
    integration that pays for getting that wrong. Collection changes where the
    food is handed over, not what may be asked of somebody in exchange.
    """
    return {
        "id": COLLECT,
        # ⚠️ THE SCREEN TITLE IS LAYOUT, NOT DATA — it is baked into the Flow
        # JSON and changing it is a republish. It stays as it is: v3 serves
        # collections and tables from one screen, the heading slot says which,
        # and a title that named only one of them is a cosmetic cost against an
        # irreversible act.
        "title": "Collect your order",
        "terminal": False,
        "data": {
            "heading": {"type": "string", "__example__": "Collect from Bawarchi"},
            "total_line": {
                "type": "string",
                # ₹5, not ₹7.50: this is the COLLECTION screen, and §187
                # priced a collection lower. An example carrying the delivery
                # figure is the one a reader would copy into a renderer.
                "__example__": "Total ₹466 including tax and the ₹5 platform fee",
            },
            "policy_url": {"type": "string", "__example__": "https://x/legal"},
            "restaurant_name": {"type": "string", "__example__": "Bawarchi"},
            "taste_default": {"type": "boolean", "__example__": False},
        },
        "layout": {
            "type": "SingleColumnLayout",
            "children": [
                {
                    "type": "Form",
                    "name": "collect",
                    "children": [
                        {"type": "TextSubheading", "text": "${data.heading}"},
                        {"type": "TextBody", "text": "${data.total_line}"},
                        {"type": "OptIn", "name": "terms", "required": True,
                         "on-click-action": {
                             "name": "open_url",
                             "url": "${data.policy_url}",
                         },
                         "label": "I accept the Terms and Privacy Policy"},
                        {"type": "OptIn", "name": "taste", "required": True,
                         "label": (
                             "Remember what I like, so other NOKVO restaurants "
                             "can suggest dishes for me"
                         )},
                        {"type": "OptIn", "name": "promos",
                         "label": (
                             "Send me offers and new dishes from "
                             "${data.restaurant_name}"
                         )},
                        {"type": "Footer", "label": "Continue",
                         "on-click-action": {"name": "data_exchange", "payload": {
                             "step": "collect",
                             "terms": "${form.terms}",
                             "taste": "${form.taste}",
                             "promos": "${form.promos}",
                         }}},
                    ],
                }
            ],
        },
    }


def collect_data(totals, policy_url: str, *, restaurant_name: str,
                 taste_consented: bool) -> dict:
    """What the COLLECT screen shows.

    ⚠️ THE TOTAL IS NAMED WITHOUT QUALIFICATION, AND THAT IS THE DIFFERENCE.
    `v2.address_data` has to hedge — "delivery is added once you choose an
    address" — because a per-kilometre fee is unknowable until there is a door.
    There is no door here and no fee, so the number on this screen is the
    number on the bill.

    ⚠️ **AND IT SERVES TWO MODES SINCE §190, SO THE HEADING ASKS WHICH.** This
    screen is reached whenever nobody is delivering, which is true of a
    collection and of a table — and "Collect from Bawarchi" told a diner sitting
    in Bawarchi's dining room to go and fetch their own dinner. The heading is a
    data slot, so saying which costs nothing and needs no republish; the SCREEN
    is the same screen, which is what §169 promised dine-in would reuse.
    """
    dine_in = getattr(totals, "mode", None) is FulfilmentMode.dine_in
    return {
        "heading": (
            "Your table"
            if dine_in
            else f"Collect from {restaurant_name}" if restaurant_name
            else "Collect your order"
        ),
        # `delivery=False`: this is the collection screen, and §169's whole
        # point is that a takeaway order has no delivery line to include.
        "total_line": (
            f"Total {rupees(totals.total_paise)}, including "
            f"{includes_phrase(totals.service_paise, delivery=False)}."
        ),
        "policy_url": policy_url,
        "restaurant_name": restaurant_name or EMPTY,
        "taste_default": bool(taste_consented),
    }


def fits(groups: list) -> bool:
    """Whether the cart's questions fit the pool. `MAX_GROUPS` slots, total."""
    return 0 < len(groups) <= MAX_GROUPS


def enabled(restaurant_id: int) -> bool:
    # §227: no tenant cohort, for `order_flow_v2.enabled`'s reason.
    return settings.ordering_flow_v3_enabled


@dataclass(frozen=True)
class Questions:
    """The cart's option groups, split by whether anybody still owes an answer.

    ⚠️ **THE SPLIT IS NEW AND IT IS THE ITEMS SCREEN'S DOING.** While every cart
    was built in the chat, every group on the OPTIONS screen was a
    RE-selection — the diner had answered when the dish went in, which is why
    the screen's own subheading says "your picks are already selected". A dish
    ticked on ITEMS arrives with its required question still open, and that
    question is the difference between an order that can be placed and one
    `place_order` refuses on the last screen.
    """

    #: `(line, group)` for required groups nobody has answered yet.
    outstanding: list[tuple]
    #: `(line, group)` for everything else — answered, or optional.
    answered: list[tuple]

    def all(self) -> list[tuple]:
        """Every question, outstanding ones first."""
        return [*self.outstanding, *self.answered]

    def pool(self) -> list[tuple]:
        """What OPTIONS should ask, or an empty list to skip the screen.

        TWO RULES, AND ONLY THE SECOND ONE IS NEW.

        Nothing outstanding means every pair here is a re-selection, so `fits`
        decides and an overflowing pool is REFUSED rather than subset — "showing
        a diner four of their six questions and silently keeping the rest is
        worse than showing none". Unchanged, and it is still the common case.

        ⚠️ **SOMETHING OUTSTANDING AND THE POOL TRUNCATES INSTEAD, OUTSTANDING
        FIRST.** Refusing would leave a required question unasked, and
        `place_order` then refuses the whole order after the address and the
        consent ticks with no way back. What truncation drops is a re-selection
        of something the diner has ALREADY answered, which costs them nothing —
        so the old rule is kept exactly where its reasoning still holds.
        """
        if not self.outstanding:
            return self.answered if fits(self.answered) else []
        return self.all()[:MAX_GROUPS]


async def cart_questions(db, restaurant_id: int, diner: str) -> Questions:
    """Every question the current cart asks, in cart order, split by urgency.

    Flattened across lines, because the screen is one pool. `unanswered_required`
    is asked per line rather than re-derived here: two copies of that condition
    is how one of them ends up with one term.
    """
    from app.cart.options import groups_for, unanswered_required

    lines, _ = await _view(db, restaurant_id, diner)
    outstanding: list[tuple] = []
    answered: list[tuple] = []
    for line in lines:
        open_ids = {
            group.id
            for group in await unanswered_required(
                db, line.menu_item_id, line.customizations
            )
        }
        for group in await groups_for(db, line.menu_item_id):
            target = outstanding if group.id in open_ids else answered
            target.append((line, group))
    return Questions(outstanding=outstanding, answered=answered)


async def cart_groups(db, restaurant_id: int, diner: str) -> list[tuple]:
    """`(line, group)` for every question the current cart asks, in cart order.

    Kept as the plain reading of `cart_questions` — the pool rules live on
    `Questions`, and a caller that only wants the list should not have to know
    about them.
    """
    return (await cart_questions(db, restaurant_id, diner)).all()


async def _view(db, restaurant_id: int, diner: str):
    from app.chat.navigation import CartNavigation

    return await CartNavigation(db)._view(restaurant_id, diner)


def options_data(pairs: list) -> tuple[dict, dict]:
    """Screen data for the pooled groups, and the slot→group map to read back.

    The map is what makes the submission legible: slot `s3` means nothing
    without knowing which line and which group it was rendered for, and the
    diner's own form cannot be trusted to say.
    """
    data: dict = {
        "heading": "How would you like it?",
        "subheading": "Your picks are already selected — change what you like.",
    }
    slots: dict[str, dict] = {}
    for index in range(1, MAX_GROUPS + 1):
        line, group = pairs[index - 1] if index <= len(pairs) else (None, None)
        single = bool(group and group.single)
        data[f"g{index}_single"] = bool(group) and single
        data[f"g{index}_multi"] = bool(group) and not single
        # ⚠️ THE DISH NAME IS THE POINT. `customize.py` can head the screen
        # with one dish because it is about one dish; here "Spice" alone would
        # be ambiguous the moment a cart holds two things that ask it.
        data[f"g{index}_title"] = (
            f"{line.name} — {customizemod._title(group)}" if group else "-"
        )
        data[f"g{index}_options"] = (
            [
                {"id": str(option.id), "title": customizemod.option_label(option)}
                for option in group.options
            ]
            if group
            else []
        )
        chosen = [
            str(option_id)
            for option_id in (line.customizations or {}).get(str(group.id), [])
        ] if group and line else []
        data[f"g{index}_init"] = chosen[0] if (single and chosen) else EMPTY
        data[f"g{index}_init_multi"] = [] if single else chosen
        if group:
            slots[f"{customizemod.SINGLE}{index}"] = {
                "line": line.cart_item_id, "group": group.id,
            }
            slots[f"{customizemod.MULTI}{index}"] = {
                "line": line.cart_item_id, "group": group.id,
            }
    return data, slots


def _subheading(lines: list, refused: list | tuple) -> str:
    """What the quantity screen says above the dropdowns.

    ⚠️ **A DISH THAT COULD NOT BE ADDED IS NAMED HERE, NOT COUNTED AND NOT
    SWALLOWED.** `table_flow` logs a refused pick and moves on — survivable
    when a table menu is short and the diner can see their own round, and not
    survivable as the front door, where "I tapped four things and three
    arrived" is the whole experience. "1 item could not be added" is the
    message that generates a phone call; the dish name is what the diner is
    actually looking for.

    ⚠️ **AND AN EMPTY ORDER SAYS HOW TO GET BACK**, because nothing can
    navigate to SECTIONS a second time. Re-opening the form is the way, and it
    works precisely because `_send` REUSES a live token rather than rotating
    it — the message in the chat still resolves.

    ⚠️ **SINCE §202 THAT SENTENCE CARRIES MORE WEIGHT.** One screen held every
    category, so "add from another section" was a scroll; with a drill-down it
    is a second opening of the form, and this is the only place a diner is told
    so.
    """
    base = "Set quantities, then choose where to deliver."
    note = ""
    if refused:
        names = ", ".join(refused[:3])
        if len(refused) > 3:
            names += f" and {len(refused) - 3} more"
        note = (
            f"{names} could not be added — tell us in the chat and we will sort "
            "it out. "
        )
    if not lines:
        return (
            f"{note}Nothing in your order yet. Close this and tap the button "
            "again to pick a dish."
        )
    return (
        f"{note}{base} To add from another section, close this and tap the "
        "button again."
    )


def cart_data(
    lines: list,
    totals,
    orderers: dict[str, str] | None = None,
    *,
    refused: list | tuple = (),
) -> tuple[dict, dict]:
    """Screen data for the quantity dropdowns, and the slot→line map."""
    # ⚠️ THE TOTAL ON THIS SCREEN IS BEFORE DELIVERY WHEN THE KITCHEN CHARGES
    # BY THE KILOMETRE (README §146) — there is no address yet, so there is no
    # distance. Naming the rate beside it is the difference between a number
    # that grows for no stated reason and one the diner was warned about.
    total = f"Total {rupees(totals.total_paise)}"
    if totals.unpriced_delivery:
        total += f" + delivery, {rupees(totals.delivery_per_km_paise)}/km"
    data: dict = {
        "heading": "Your order",
        "subheading": _subheading(lines, refused),
        "total_line": total,
    }
    slots: dict[str, int] = {}
    for index in range(1, MAX_LINES + 1):
        line = lines[index - 1] if index <= len(lines) else None
        data[f"l{index}_visible"] = line is not None
        # The name before the price, for `flow.screen_data`'s reason: a label
        # that truncates should lose the price, not whose dish it is.
        data[f"l{index}_label"] = (
            f"{line.name}{render.ordered_by(line, orderers)}"
            f" — {rupees(line.unit_price_paise)} each"
            if line
            else "-"
        )
        data[f"l{index}_qty"] = str(line.quantity) if line else "0"
        if line:
            slots[f"q{index}"] = line.cart_item_id
    return data, slots


async def offer(db, account, restaurant, diner: str):
    """The whole checkout as one form, or None to fall to the surface below.

    ⚠️ **THE CHECKOUT ENTRY. `browse` IS THE OTHER ONE, AND THEY SEND THE SAME
    FORM.** This is reached from the cart — a diner who has already built one,
    in the chat or by voice, and asked to pay. Its gates are about a cart;
    `browse`'s are not, because a diner with no cart is exactly who the menu
    screen is for. Everything from the token down is `_send`, once, so the two
    cannot drift apart on the one rule that bit hardest (reuse, not rotate).

    ⚠️ THE ENTRY SCREEN IS NO LONGER CHOSEN ANYWHERE. It is SECTIONS, the
    routing model's only root since the menu moved inside the form. Whether the
    cart asks any questions is decided three screens later, in `exchange`.
    """
    from app.chat.navigation import CartNavigation

    # ⚠️ EVERY `return None` IS RECORDED, and this file shipped without that.
    # §68's rule is one function so the reasons stay a closed set — four silent
    # returns is exactly how "why is it not using flows" became unanswerable
    # the first time. Falling to v2 is correct behaviour; falling to v2 for a
    # reason nobody can name is not.
    from app.chat.navigation import _flow_skipped

    if not enabled(restaurant.id):
        _flow_skipped("checkout_v3", "not_enabled", restaurant.id)
        return None
    if not getattr(account, "cart_flow_v3_id", None):
        _flow_skipped("checkout_v3", "not_provisioned", restaurant.id)
        return None
    # ⚠️ **A DRAFT RENDERS FOR NOBODY, SO DECLINE AND LET THE LADDER RUN
    # (§228).** `activate()` provisions every flow and `ensure_order_flow` never
    # publishes, so a newly onboarded restaurant has seven DRAFTS. Sending one
    # anyway succeeds — accepted response, message id — and shows the diner a
    # form that does nothing, which is the one failure §103's ladder cannot
    # route around. Silence here is NOT a draft: an unrecorded status declines
    # nothing, because every account predates the column.
    if known_draft(account, "cart_flow_v3_id"):
        _flow_skipped("checkout_v3", "draft", restaurant.id)
        return None
    # ⚠️ **§231: NO KEY MEANS NOTHING CAN DECRYPT THE EXCHANGE.** Meta encrypts
    # with whatever public key the SENDING NUMBER holds; with none the send is
    # accepted, the diner taps, and our endpoint cannot read the request. A
    # succeeding send is the one thing the ladder cannot route around.
    if no_flow_key(account):
        _flow_skipped("checkout_v3", "no_key", restaurant.id)
        return None

    lines, totals = await CartNavigation(db)._view(restaurant.id, diner)  # noqa: SLF001
    if not lines:
        _flow_skipped("checkout_v3", "empty_cart", restaurant.id)
        return None
    if not totals.meets_minimum:
        _flow_skipped("checkout_v3", "below_minimum", restaurant.id)
        return None
    if len(lines) > MAX_LINES:
        # More lines than the quantity screen has slots. `flow.py:fits` makes
        # the same call for the same reason: a form that silently omits two of
        # a diner's dishes is worse than no form.
        _flow_skipped("checkout_v3", "cart_too_large", restaurant.id)
        return None

    return await _send(
        db, account, restaurant, diner,
        cta="Place order",
        body=f"{restaurant.name} — confirm your order",
        caller="checkout_v3",
    )


async def browse(db, account, restaurant, diner: str):
    """The menu-first entry: the same form, opened to order rather than to pay.

    ⚠️ **THIS IS THE RUNG `menu_picker.offer` HAS BEEN STANDING ON.**
    `navigation.order_from` has always preferred a Flow to the category list —
    "the Flow IS the menu here" — and the flow in that slot shows eight dishes
    a page as bare dropdown labels, because it predates a `CheckboxGroup` that
    takes a dynamic `data-source` with a picture on every row. Same rung, the
    screen §191 proved, and the whole order behind it instead of a hand-back to
    the chat.

    ⚠️ **AND IT REQUIRES NO CART, WHICH IS THE POINT.** `offer` refuses an empty
    one because a checkout needs something to check out. A menu is precisely
    what a diner with no cart wants, and the minimum is still enforced where it
    has always been enforced — `order_flow_v2.submitted` refuses to PLACE an
    order that is empty or below it.
    """
    from app.chat.navigation import _flow_skipped

    if not enabled(restaurant.id):
        _flow_skipped("browse_v3", "not_enabled", restaurant.id)
        return None
    if not getattr(account, "cart_flow_v3_id", None):
        _flow_skipped("browse_v3", "not_provisioned", restaurant.id)
        return None
    # §228: a draft menu renders for nobody; `menu_picker` below works.
    if known_draft(account, "cart_flow_v3_id"):
        _flow_skipped("browse_v3", "draft", restaurant.id)
        return None
    # §231: and neither does one nothing can decrypt.
    if no_flow_key(account):
        _flow_skipped("browse_v3", "no_key", restaurant.id)
        return None

    return await _send(
        db, account, restaurant, diner,
        cta="See the menu",
        body=f"{restaurant.name} — see the menu and order",
        caller="browse_v3",
    )


async def _send(
    db, account, restaurant, diner: str, *, cta: str, body: str, caller: str
):
    """The form message itself: the menu gates, the token, the slot, the send.

    ⚠️ **THE MENU GATES LIVE HERE BECAUSE BOTH ENTRIES OPEN ON SECTIONS.** A form
    whose first screen cannot be built is a form that opens on "Something went
    wrong", so neither entry may skip them — and `_flow_skipped` names which
    entry declined, because "why did this restaurant get a list instead of the
    form" has to stay answerable (§68).
    """
    from app.chat.navigation import _flow_skipped, _put_slot, _session, _slot
    from app.channels import payloads
    import secrets as _secrets

    sections = await menu_sections(db, restaurant.id)
    if not sections:
        # ⚠️ A `data-source` BOUND TO AN EMPTY ARRAY behind a visible component
        # is one of §44's refusals, and a kitchen with nothing available has
        # nothing to put on either screen anyway.
        _flow_skipped(caller, "no_dishes", restaurant.id)
        return None
    if len(sections) > MAX_SECTIONS:
        # Refused, not truncated — `flow.py:fits`' rule. A form showing part of
        # a menu is worse than a list showing all of it.
        _flow_skipped(caller, "too_many_sections", restaurant.id)
        return None
    # ⚠️ **CHECKED AT SEND, NOT ON THE SCREEN THAT WOULD OVERFLOW.** A diner
    # must not pick a section and be handed a short version of it — and ITEMS
    # has no way back to choose a different one, so discovering this mid-form is
    # a dead end. §201 asked this of the whole menu; §202 asks it of the fattest
    # section, which is why a normal full menu now passes.
    fattest = max(count for _, _, count in sections)
    if fattest > MAX_DISHES_PER_SECTION:
        _flow_skipped(caller, "section_too_large", restaurant.id)
        return None

    session = await _session(db, restaurant.id, diner)

    # ⚠️ THE LIVE TOKEN IS REUSED WHILE A CHECKOUT IS STILL OPEN, AND MINTING A
    # NEW ONE PER SEND IS WHAT MADE OLD MESSAGES DEAD ENDS.
    #
    # `flow_v2_token` is one column. Every send used to overwrite it, so a
    # diner who asked to check out twice had two "Place order" buttons in the
    # chat and only the second one worked — the first reached the endpoint with
    # a token matching no session, which could not be answered with any screen
    # and rendered as "Something went wrong". Nothing distinguished that from a
    # broken endpoint, on the handset or in the log.
    #
    # Rotation bought nothing here. What stops a form being submitted twice is
    # `submitted` CLEARING the token before it places anything, and that is
    # untouched: the token still dies at submission, and `idle._forget` still
    # drops it on a reset. What it costs is that a stale button opens the
    # CURRENT cart — which is right, because every screen is built from live
    # state when Meta opens the form and none of it was baked into the send.
    #
    # ⚠️ AND IT IS NOW ALSO WHAT MAKES THE MENU RE-OPENABLE. Nothing can
    # navigate back to SECTIONS once the form has left it, so "close it and tap
    # the button again" is the only way back — and since §202 that is also how a
    # diner adds from a SECOND section — and that only works because the
    # message in the chat still resolves to this session.
    #
    # Reused only when a v3 form is the one already open. The slot, not the
    # token, is what tells the endpoint which handler owns a request, so
    # carrying a token across from v2 would hand v2's message to v3.
    token = session.flow_v2_token
    if not token or not _slot(session, SLOT):
        token = _secrets.token_urlsafe(24)
    # The same column v2 uses, for the same reason: a decrypted callback names
    # no diner, so the token is the only way back. One column serves both
    # because a diner is never inside two checkout forms at once.
    session.flow_v2_token = token

    # ⚠️ NO SCREEN DATA IN THE SEND. `payloads.flow` drops it when `live` is
    # set, and it is right to: "a `data_exchange` open carries no baked data —
    # the endpoint answers with it. Sending both would render the stale copy
    # first and then replace it." So the entry screen is RECORDED here and
    # built in `exchange` when Meta opens the form.
    # ⚠️ THE FLOW ID IS RECORDED, NOT JUST THE TOKEN. A WhatsApp flow message
    # embeds the flow id it was sent with and lives in the chat forever, so a
    # message sent against a PREVIOUS flow object is tappable months later —
    # and a published flow can never be corrected, only replaced. Without this
    # the endpoint cannot tell "the current form" from "a form whose object was
    # superseded", and the second one is indistinguishable from a real bug:
    # it fails on Meta's side with a routing error we did not cause and cannot
    # fix. See §120.
    _put_slot(session, SLOT, {
        "flow_token": token,
        "screen": SECTIONS,
        "slots": {},
        "flow_id": str(account.cart_flow_v3_id),
    })
    await db.commit()

    return payloads.flow(
        "",
        flow_id=account.cart_flow_v3_id,
        flow_token=token,
        cta=cta,
        body=body,
        screen=SECTIONS,
        data={},
        live=True,
        # ⚠️ DRAFT UNTIL SOMEBODY HAS WALKED IT ON A HANDSET. §103's rule, and
        # the reason v2 shipped the way it did: a published flow can never be
        # edited, so the rehearsal has to happen while editing is still legal.
        # ⚠️ PER TENANT SINCE §226, for `table_flow`'s reason: a Flow belongs
        # to a WABA and is born DRAFT, so one deployment-wide boolean is wrong
        # for every tenant not in the same state as the first.
        draft=not published_flow(
            account, "cart_flow_v3_id",
            default=settings.ordering_flow_v3_published,
        ),
    )


async def exchange(db, account, session, request) -> dict:
    """One call from the open form. Returns the screen to show next.

    Dispatches on the screen the diner just left. ADDRESS is v2's, delegated
    rather than copied — it is the same screen, and two implementations of one
    geocoding rule is how they drift.
    """
    from app.chat.navigation import _put_slot, _slot

    diner = session.diner_wa_id
    screen = getattr(request, "screen", None) or ""

    if screen == ADDRESS:
        return await v2.exchange(db, account, session, request)

    stored = _slot(session, SLOT)
    answers = getattr(request, "data", None) or {}
    action = str(getattr(request, "action", "") or "").upper()

    if action == "INIT" or not screen:
        # ⚠️ A MESSAGE FROM A SUPERSEDED FLOW OBJECT CANNOT BE SERVED, and
        # saying so in the log is the whole value of this branch. Every screen
        # we could answer with is a root of the CURRENT flow and may be a
        # non-root of the old one, which Meta refuses — so the diner sees
        # "Something went wrong" through no fault of the running code, and
        # whoever investigates finds a perfectly healthy endpoint. That cost a
        # full day. It is answered normally regardless: best effort beats a
        # deliberate dead end, and a flow whose shape happens to match will
        # still open.
        minted_for = str((stored or {}).get("flow_id") or "")
        current = str(getattr(account, "cart_flow_v3_id", "") or "")
        if minted_for and current and minted_for != current:
            log.warning(
                "flow message was minted for flow %s but this tenant now uses "
                "%s — a tap on an old chat message, not a fault; the diner "
                "should be sent a fresh one",
                minted_for, current,
            )
        # The form just opened. Build whichever screen `offer` chose, and
        # record the slot map the submission will be read against.
        return await _entry(db, account.restaurant_id, diner, session, stored)

    if screen == SECTIONS:
        # ⚠️ **THE MODE IS ANSWERED HERE AND APPLIED HERE, BEFORE ANY DISH.**
        # `calculate_totals` reads it off the cart, so an answer applied later
        # would price the first total the diner sees with the old one — §183's
        # entire reason for asking before the menu rather than at checkout.
        await _choose_mode(db, account.restaurant_id, diner, answers)
        return await _to_items(
            db, account.restaurant_id, diner, session, stored, answers
        )

    if screen == ITEMS:
        refused = await _add_picked(db, account.restaurant_id, diner, answers)
        refused += await _drop_unaskable(db, account.restaurant_id, diner)
        return await _to_cart(
            db, account.restaurant_id, diner, session, stored, refused
        )

    if screen == CART:
        await _apply_quantities(db, account.restaurant_id, diner, stored, answers)
        # ⚠️ THE FORK, AND IT LIVES HERE RATHER THAN IN THE FLOW JSON. "Options
        # if applicable" is a conditional, and a conditional inside Flow JSON is
        # the `If` construct this codebase has refused three times as unproven
        # and permanent. The endpoint naming the next screen is the proven way
        # to express it — it is what `data_api_version` is for.
        pairs = (await cart_questions(db, account.restaurant_id, diner)).pool()
        if pairs:
            data, slots = options_data(pairs)
            _put_slot(session, SLOT, {**stored, "screen": OPTIONS, "slots": slots})
            await db.commit()
            return {"screen": OPTIONS, "data": data}
        return await _to_address(db, account.restaurant_id, diner, session, stored)

    if screen == OPTIONS:
        await _apply_options(db, account.restaurant_id, diner, stored, answers)
        return await _to_address(db, account.restaurant_id, diner, session, stored)

    if screen == COLLECT:
        # ⚠️ THE TICKS ARE CARRIED IN THE SLOT, NOT ACTED ON YET. `submitted`
        # records consent and places the order in one unit of work when CONFIRM
        # completes; writing a marketing permission here would grant it to
        # somebody who then abandoned the form on the next screen.
        from app.chat.navigation import _put_slot

        from app.models.restaurant import Restaurant as _Restaurant
        from app.orders import payments

        lines, totals = await _view(db, account.restaurant_id, diner)
        restaurant = await db.get(_Restaurant, account.restaurant_id)

        paying = payments.enabled(restaurant) if restaurant else False
        _put_slot(
            session,
            SLOT,
            {
                **stored,
                "screen": CONFIRM,
                "slots": {},
                "takeaway": True,
                "terms": bool(answers.get("terms")),
                "taste": bool(answers.get("taste")),
                "promos": bool(answers.get("promos")),
            },
        )
        await db.commit()
        # ⚠️ `exact=True` WITHOUT ASKING `settled`. A collection has no address
        # coming and no fee to move, which is the one case `settled` answers
        # True for anyway — see `order_flow_v2.settled`.
        return {
            "screen": CONFIRM,
            "data": v2.confirm_data(
                heading="Confirm your order",
                resolved=(
                    f"Collect from {restaurant.name}" if restaurant
                    else "Collect from the restaurant"
                ),
                candidates=[],
                **v2.money_lines(totals, paying=paying, exact=True),
            ),
        }

    # An unknown screen is a flow definition that has moved on without this
    # code. Answering with the cart is the honest recovery: it is always true.
    lines, totals = await _view(db, account.restaurant_id, diner)
    data, _ = cart_data(
        lines, totals, await sittings.labels_at(db, account.restaurant_id, diner)
    )
    return {"screen": CART, "data": data}


async def _choose_mode(db, restaurant_id: int, diner: str, answers) -> None:
    """Record the fulfilment answer the menu screen asked for, if it asked one.

    ⚠️ **THE ANSWER GOES ON THE CART, AND THIS IS `navigation._choose_mode`'S
    RULE RATHER THAN A SECOND COPY OF IT.** "`calculate_totals` reads the mode
    off the cart and every screen the diner sees is rendered from that, so an
    answer parked anywhere else is an answer six surfaces would each have to
    remember to look up."

    ⚠️ **AND THE KITCHEN'S OFFER IS RE-CHECKED, EVEN THOUGH WE RENDERED THE
    RADIO.** A `mode` in a form submission is diner-supplied by the time it
    arrives here, exactly as a reply id is, and a kitchen that switched to
    `takeaway_only` while the form sat open must not be handed a delivery —
    `navigation._offers` refuses a stale tap for the same reason.
    """
    from app.chat.navigation import _mode, _offers
    from app.models.restaurant import Restaurant

    raw = str(answers.get("mode") or "").strip()
    if not raw or raw == EMPTY:
        return
    mode = _mode(raw)
    restaurant = await db.get(Restaurant, restaurant_id)
    if (
        mode is None
        or restaurant is None
        or not _offers(restaurant.fulfilment_modes, mode)
    ):
        log.info(
            "ignored fulfilment mode %r for restaurant %s", raw, restaurant_id
        )
        return

    cart = await CartService(db).get_cart(restaurant_id, diner, create=True)
    if cart is None:  # pragma: no cover — `create=True` returns or raises
        return
    cart.fulfilment_mode = mode
    # ⚠️ `chosen`, UNCONDITIONALLY, AND THAT IS NOT `navigation._answered`'S
    # CASE. That helper withholds the claim when nobody was offered a choice —
    # a lone "Place order" button is a checkout, not an answer. This radio is
    # only rendered where the kitchen asks, so reaching here with a legal mode
    # IS a diner choosing.
    cart.fulfilment_chosen = True
    await db.commit()


async def _add_picked(db, restaurant_id: int, diner: str, answers) -> list[str]:
    """Add every ticked dish, one each. Returns the names nothing could add.

    ⚠️ **ADDED INCOMPLETE ON PURPOSE, WHICH IS `app/catalog/intake.py`'S
    PRECEDENT AND NOT A NEW LIBERTY.** A checkbox cannot ask what spice level a
    biryani is, so a dish carrying a required question is refused by
    `price_options` and vanishes between the tap and the next screen —
    `table_flow` logs exactly that and moves on, which is survivable for a short
    table menu and is not survivable for a delivery menu full of half-and-full
    plates. `price_options` states the invariant that actually matters: "not 'no
    cart line is incomplete' but 'no ORDER is placed with a required question
    unanswered'", held by `place_order`. The OPTIONS screen is where this flow
    answers it, one screen later.

    ⚠️ **DEFAULTS GO TO OPTIONAL GROUPS ONLY.** `default_selection`'s own rule —
    "a required group's default is a convenience for pre-ticking the flow, never
    a substitute for asking" — and handing it the whole list would answer a
    required question on the diner's behalf, which `unanswered_required` would
    then report as answered and `place_order` would wave straight through.

    ⚠️ **QUANTITY ONE, EVERY TIME.** `table_flow`'s rule: a checkbox says "I want
    this", not "how many", and the CART screen's dropdowns already ask.
    """
    from app.cart.errors import CartError
    from app.cart.options import default_selection, groups_for

    raw = answers.get("picked")
    if raw in (None, "", EMPTY):
        return []

    carts = CartService(db, autocommit=False)
    refused: list[str] = []
    for value in raw if isinstance(raw, list) else [raw]:
        try:
            dish_id = int(str(value))
        except (TypeError, ValueError):
            continue
        groups = await groups_for(db, dish_id)
        try:
            await carts.add_item(
                restaurant_id,
                diner,
                dish_id,
                1,
                default_selection([g for g in groups if not g.required]),
                require_complete=False,
            )
        except CartError as exc:
            # Sold out between the send and the tap, a portion cap, or an id
            # this restaurant does not own — `_owned_menu_item` refuses that
            # last one, which is why nothing here checks ownership itself.
            log.info(
                "could not add dish %s from the items screen: %s", dish_id, exc
            )
            refused.append(await _dish_name(db, restaurant_id, dish_id))
    await db.commit()
    return refused


async def _dish_name(db, restaurant_id: int, dish_id: int) -> str:
    """What to call a dish that could not be added. Never raises.

    ⚠️ **ONLY EVER THIS RESTAURANT'S OWN DISH.** The ids arrive in a form
    submission, so a forged one is reachable — `_owned_menu_item` is what
    refuses to ADD it, and naming it anyway on the next screen would turn a
    refusal into a way to read another tenant's menu one dish at a time.
    """
    dish = await db.get(MenuItem, dish_id)
    if dish is None or dish.restaurant_id != restaurant_id:
        return "One dish"
    return dish.name


async def _drop_unaskable(db, restaurant_id: int, diner: str) -> list[str]:
    """Remove lines whose required questions the form cannot fit. Names them.

    ⚠️ **BECAUSE THE ALTERNATIVE IS AN ORDER THAT CAN NEVER BE PLACED.** The
    OPTIONS pool holds `MAX_GROUPS` questions. A cart whose OUTSTANDING ones
    overflow that keeps lines nobody will ever be shown a question for, and
    `place_order` then refuses the whole order on the last screen — after the
    address, after the consent ticks, with no way back and nothing on screen
    explaining which dish did it. Dropping a dish and SAYING SO costs the diner
    one dish; keeping it costs them the order.

    ⚠️ **AND IT DROPS THE NEWEST PICKS FIRST.** Everything that was already in
    the cart had its questions answered somewhere else — in the chat, by voice,
    on an earlier pass — so the lines overflowing the pool are the ones this
    screen just added, and they are the ones still fresh in the diner's mind to
    ask us about.
    """
    from app.cart.errors import CartError
    from app.cart.options import unanswered_required

    lines, _ = await _view(db, restaurant_id, diner)
    outstanding = {
        line.cart_item_id: len(
            await unanswered_required(db, line.menu_item_id, line.customizations)
        )
        for line in lines
    }
    if sum(outstanding.values()) <= MAX_GROUPS:
        return []

    carts = CartService(db, autocommit=False)
    dropped: list[str] = []
    for line in reversed(lines):
        if sum(outstanding.values()) <= MAX_GROUPS:
            break
        if not outstanding.get(line.cart_item_id):
            continue
        try:
            await carts.remove_item(restaurant_id, diner, line.cart_item_id)
        except CartError:  # pragma: no cover — it was read a moment ago
            continue
        outstanding.pop(line.cart_item_id, None)
        dropped.append(line.name)
    await db.commit()
    log.info(
        "restaurant %s: dropped %s from the menu screen — more required "
        "questions than the options pool holds",
        restaurant_id, dropped,
    )
    return dropped


async def _apply_options(db, restaurant_id: int, diner: str, stored, answers) -> None:
    """Re-select a line's options. Remove-and-add, because the key changes.

    `variant_key` is part of `uq_cart_line`, so changing what is in a dish is
    not an update to a row — it IS a different row. Doing it in that order also
    means `price_options` re-reads every price, so nothing the form said about
    money is ever believed.
    """
    from app.cart.errors import CartError
    from app.cart.options import JOIN

    slots = (stored or {}).get("slots") or {}
    carts = CartService(db, autocommit=False)
    lines, _ = await _view(db, restaurant_id, diner)
    by_id = {line.cart_item_id: line for line in lines}

    chosen: dict[int, dict[str, list[str]]] = {}
    for name, target in slots.items():
        raw = answers.get(name)
        if raw in (None, "", EMPTY, []):
            continue
        picked = [str(v) for v in (raw if isinstance(raw, list) else [raw])]
        picked = [v for v in picked if v and v != EMPTY]
        if not picked:
            continue
        # ⚠️ A JOINED STRING, NOT A LIST. `app/cart/options.py:parse_selection`
        # reads one group's value with `str(value).split(JOIN)`, so handing it
        # `["12"]` stringifies to `"['12']"`, parses to nothing, and the group
        # is then refused as unanswered — a required group silently failing on
        # a selection the diner did make.
        chosen.setdefault(int(target["line"]), {})[str(target["group"])] = JOIN.join(
            picked
        )

    for line_id, selection in chosen.items():
        line = by_id.get(line_id)
        if line is None:
            continue
        try:
            await carts.remove_item(restaurant_id, diner, line_id)
            await carts.add_item(
                restaurant_id, diner, line.menu_item_id, line.quantity, selection
            )
        except CartError:
            # The dish went away or the combination is illegal. The diner keeps
            # what they had; `price_options` names the group when it refuses.
            log.info("could not re-select options for line %s", line_id)
    await db.commit()


async def _apply_quantities(db, restaurant_id: int, diner: str, stored, answers) -> None:
    """Set quantities. Zero removes, matching `flow.py:read_response`."""
    from app.cart.errors import CartError

    slots = (stored or {}).get("slots") or {}
    carts = CartService(db, autocommit=False)
    for name, line_id in slots.items():
        raw = str(answers.get(name, "")).strip()
        if not raw.isdigit():
            continue
        wanted = int(raw)
        try:
            if wanted <= 0:
                await carts.remove_item(restaurant_id, diner, int(line_id))
            else:
                await carts.update_item_quantity(
                    restaurant_id, diner, int(line_id), wanted
                )
        except CartError:
            log.info("could not set quantity for line %s", line_id)
    await db.commit()


async def submitted(db, restaurant, diner: str, response: dict, session) -> list[dict]:
    """The CONFIRM screen's `complete`. v2's, because it is the same screen."""
    return await v2.submitted(db, restaurant, diner, response, session)


async def _entry(db, restaurant_id: int, diner: str, session, stored) -> dict:
    """The first screen, built when Meta opens the form rather than at send.

    Always SECTIONS — the only root in the routing model since the menu moved
    inside the form, and therefore the only screen Meta will accept in an INIT
    reply. See `flow_json`. A cart that is already full opens here too, and
    `sections_data` is where that is made to read as "add more, or review".
    """
    from app.chat.navigation import _put_slot
    from app.models.restaurant import Restaurant

    restaurant = await db.get(Restaurant, restaurant_id)
    _, totals = await _view(db, restaurant_id, diner)
    # ⚠️ READ, NEVER CREATED. `navigation.unanswered_fulfilment` makes the same
    # call for the same reason: opening a menu must not write a cart row, and a
    # diner with no cart has plainly not answered anything.
    cart = await CartService(db).get_cart(restaurant_id, diner)
    _put_slot(session, SLOT, {**(stored or {}), "screen": SECTIONS, "slots": {}})
    await db.commit()
    return {
        "screen": SECTIONS,
        "data": sections_data(
            restaurant,
            await menu_sections(db, restaurant_id),
            asks_mode=restaurant is not None
            and restaurant.fulfilment_modes.asks(),
            mode=_mode_id(cart),
            in_cart=totals.item_count,
        ),
    }


async def _to_items(
    db, restaurant_id: int, diner: str, session, stored, answers
) -> dict:
    """The dishes in the section just chosen.

    ⚠️ **THE SECTION IS RE-READ FROM THE MENU, NOT TRUSTED FROM THE FORM.**
    `section_dishes` is scoped by restaurant as well as by category, so an id
    naming another tenant's section returns nothing — and nothing is what this
    then shows, rather than somebody else's menu.

    ⚠️ **AN UNREADABLE OR EMPTY SECTION FALLS THROUGH TO THE CART RATHER THAN
    ANSWERING `SECTIONS` AGAIN.** The radio is `required`, so Meta should not
    send one; and re-answering with the screen the request came FROM is a
    property of Meta's routing nobody here has established. The cart is always
    a legal answer, and `_subheading` explains an empty one.
    """
    from app.chat.navigation import _put_slot

    raw = str(answers.get("section") or "").strip()
    try:
        category_id = int(raw)
    except (TypeError, ValueError):
        category_id = 0

    dishes = await section_dishes(db, restaurant_id, category_id) if category_id else []
    if not dishes:
        log.info(
            "restaurant %s: section %r has nothing to show; answering the cart",
            restaurant_id, raw,
        )
        return await _to_cart(db, restaurant_id, diner, session, stored)

    titles = {
        section_id: title for section_id, title, _ in await menu_sections(db, restaurant_id)
    }
    _, totals = await _view(db, restaurant_id, diner)
    _put_slot(
        session,
        SLOT,
        {**(stored or {}), "screen": ITEMS, "slots": {}, "section": category_id},
    )
    await db.commit()
    return {
        "screen": ITEMS,
        "data": items_data(
            titles.get(category_id, "Dishes"),
            # ⚠️ TRUNCATED HERE AND REFUSED AT SEND. `_send` declines the whole
            # form when a section overflows, so this slice cannot fire on a
            # form anybody was actually sent — it is the belt on a screen whose
            # alternative is a reply Meta rejects outright.
            dishes[:MAX_DISHES_PER_SECTION],
            in_cart=totals.item_count,
        ),
    }


def _mode_id(cart) -> str:
    """The cart's fulfilment answer as the radio's option id, or `""`.

    ⚠️ **ONLY WHEN IT WAS ACTUALLY ANSWERED.** `Cart.fulfilment_mode` always
    holds something — it is what prices the bill — and pre-selecting it on the
    strength of a default would show a diner a choice they had never made as
    one they had. `fulfilment_chosen` is the column that knows the difference,
    and `navigation._answered` is where that distinction is argued.
    """
    if cart is None or not cart.fulfilment_chosen:
        return ""
    if cart.fulfilment_mode is FulfilmentMode.delivery:
        return render.DELIVERY
    if cart.fulfilment_mode is FulfilmentMode.takeaway:
        return render.TAKEAWAY_MODE
    # A seated cart. `table_flow` owns that form; this radio has no id for it.
    return ""


async def _to_cart(
    db, restaurant_id: int, diner: str, session, stored, refused: list | tuple = ()
) -> dict:
    """The quantity screen, with anything the menu could not add named on it."""
    from app.chat.navigation import _put_slot

    lines, totals = await _view(db, restaurant_id, diner)
    data, slots = cart_data(
        lines,
        totals,
        await sittings.labels_at(db, restaurant_id, diner),
        refused=refused,
    )
    _put_slot(session, SLOT, {**(stored or {}), "screen": CART, "slots": slots})
    await db.commit()
    return {"screen": CART, "data": data}


async def _to_address(db, restaurant_id: int, diner: str, session, stored) -> dict:
    """Hand off to v2's ADDRESS screen. Reached from CART or from OPTIONS."""
    from app.chat.address import AddressBook
    from app.chat.navigation import _put_slot
    from app.legal import policy_link

    from app.models.restaurant import Restaurant

    _, totals = await _view(db, restaurant_id, diner)

    # ⚠️ **THE SECOND FORK, AND IT SITS HERE BECAUSE BOTH PATHS ARRIVE HERE.**
    # CART and OPTIONS each hand off to this function, so a takeaway branch in
    # either one alone would send half of them to ask for an address anyway.
    # One funnel, one decision — the same argument `place` makes for being the
    # only place a delivery is ever quoted.
    if totals.takeaway:
        restaurant = await db.get(Restaurant, restaurant_id)
        _put_slot(
            session,
            SLOT,
            {**(stored or {}), "screen": COLLECT, "slots": {}, "takeaway": True},
        )
        await db.commit()
        return {
            "screen": COLLECT,
            "data": collect_data(
                totals,
                policy_link(),
                restaurant_name=restaurant.name if restaurant else "",
                taste_consented=await v2._taste_consented(db, diner),  # noqa: SLF001
            ),
        }

    saved = await AddressBook(db).saved(restaurant_id, diner)
    _put_slot(session, SLOT, {**(stored or {}), "screen": ADDRESS, "slots": {}})
    await db.commit()
    # ⚠️ THE SAME ARGUMENTS v2's OWN SEND USES. This screen IS v2's — delegated
    # rather than copied — and a hand-off that dropped the consent data would
    # render the marketing tick as "offers from " with nothing after it.
    restaurant = await db.get(Restaurant, restaurant_id)
    return {
        "screen": ADDRESS,
        "data": v2.address_data(
            totals,
            saved,
            policy_link(),
            restaurant_name=restaurant.name if restaurant else "",
            taste_consented=await v2._taste_consented(db, diner),  # noqa: SLF001
        ),
    }
