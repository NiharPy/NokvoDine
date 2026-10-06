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

from sqlalchemy import select

from app.cart.service import CartService
from app.chat import customize as customizemod
from app.chat import flow as flowmod
from app.chat import order_flow_v2 as v2
from app.chat import render
from app.core.config import settings
from app.core.money import includes_phrase, rupees
from app.dine_in import sittings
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
NAME = "NOKVO Dine order v3.3"
SLOT = "order_v3"

FLOW_VERSION = v2.FLOW_VERSION
DATA_API_VERSION = v2.DATA_API_VERSION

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
        # So CART is the single root and the fork moved one screen later: the
        # endpoint sends CART -> OPTIONS when the cart asks questions and
        # CART -> ADDRESS when it does not. The conditional still lives in the
        # endpoint rather than in Flow JSON, which was the point.
        #
        # It reads better too. Quantities, then "how would you like it", then
        # where it goes — rather than being asked about spice before seeing
        # what is in the order.
        # ⚠️ EVERY EDGE DECLARED, OR META REFUSES AT UPLOAD. v2's own note on
        # this structure: "a screen reachable in the layout but absent here
        # fails at UPLOAD rather than on a phone". COLLECT is reachable from
        # both CART and OPTIONS for the same reason ADDRESS is — a takeaway
        # cart may or may not ask a question about a dish.
        "routing_model": {
            CART: [OPTIONS, ADDRESS, COLLECT],
            OPTIONS: [ADDRESS, COLLECT],
            ADDRESS: [CONFIRM],
            COLLECT: [CONFIRM],
            CONFIRM: [],
        },
        "screens": [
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
    return settings.ordering_flow_v3_enabled and (
        not settings.ordering_pilot_restaurant_ids
        or restaurant_id in settings.ordering_pilot_restaurant_ids
    )


async def cart_groups(db, restaurant_id: int, diner: str) -> list[tuple]:
    """`(line, group)` for every question the current cart asks, in cart order.

    Flattened across lines, because the screen is one pool. Capped by the
    caller via `fits` rather than truncated here: showing a diner four of their
    six questions and silently keeping the rest is worse than showing none.
    """
    from app.cart.options import groups_for

    lines, _ = await _view(db, restaurant_id, diner)
    found: list[tuple] = []
    for line in lines:
        for group in await groups_for(db, line.menu_item_id):
            found.append((line, group))
    return found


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


def cart_data(
    lines: list, totals, orderers: dict[str, str] | None = None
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
        "subheading": "Set quantities, then choose where to deliver.",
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

    ⚠️ THE ENTRY SCREEN IS CHOSEN HERE, AND THAT IS THE ROUTING. "Options if
    applicable" is a conditional, and a conditional inside Flow JSON is the
    `If` construct this codebase has twice refused as unproven and permanent.
    Picking the first screen at send time needs no construct at all: a cart
    whose dishes ask nothing simply opens on CART.
    """
    from app.chat.navigation import CartNavigation, _session
    from app.chat.address import AddressBook
    from app.legal import policy_link
    from app.channels import payloads
    import secrets as _secrets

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

    # ⚠️ ALWAYS CART. The entry screen is no longer a choice — Meta requires
    # the first screen to be a root, and CART is the only one. Whether the
    # cart asks any questions is decided one screen later, in `exchange`.
    screen = CART

    session = await _session(db, restaurant.id, diner)
    from app.chat.navigation import _put_slot, _slot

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
        "screen": screen,
        "slots": {},
        "flow_id": str(account.cart_flow_v3_id),
    })
    await db.commit()

    return payloads.flow(
        "",
        flow_id=account.cart_flow_v3_id,
        flow_token=token,
        cta="Place order",
        body=f"{restaurant.name} — confirm your order",
        screen=screen,
        data={},
        live=True,
        # ⚠️ DRAFT UNTIL SOMEBODY HAS WALKED IT ON A HANDSET. §103's rule, and
        # the reason v2 shipped the way it did: a published flow can never be
        # edited, so the rehearsal has to happen while editing is still legal.
        draft=not settings.ordering_flow_v3_published,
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

    if screen == CART:
        await _apply_quantities(db, account.restaurant_id, diner, stored, answers)
        # ⚠️ THE FORK, AND IT LIVES HERE RATHER THAN IN THE FLOW JSON. "Options
        # if applicable" is a conditional, and a conditional inside Flow JSON is
        # the `If` construct this codebase has refused three times as unproven
        # and permanent. The endpoint naming the next screen is the proven way
        # to express it — it is what `data_api_version` is for.
        pairs = await cart_groups(db, account.restaurant_id, diner)
        if fits(pairs):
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

    Always CART — the only root in the routing model, and therefore the only
    screen Meta will accept in an INIT reply. See `flow_json`.
    """
    from app.chat.navigation import _put_slot

    lines, totals = await _view(db, restaurant_id, diner)
    data, slots = cart_data(
        lines, totals, await sittings.labels_at(db, restaurant_id, diner)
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
