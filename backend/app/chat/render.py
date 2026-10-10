"""The menu as interactive lists and dish photos, multi-tenant.

Ported from `agent.py`'s presentation layer. That module renders beautifully
and cannot be reused: `RESTAURANT_SLUG = MENU["restaurant_id"]` is a module
constant, so it serves exactly one restaurant, and it reaches the backend over
HTTP rather than being part of it. Everything here takes the restaurant as an
argument.

WHAT THIS IS NOT. It does not decide what is true — no pricing, no cart
mutation, no availability judgement. It turns rows that already exist into
payloads. `ReplyComposer` still writes the sentences for questions; this
handles the parts of the conversation that are navigation.

⚠️ PAGING, NOT TRUNCATION — the §35 bug, ported along with the fix.
`payloads.list_()` caps at ten rows ACROSS ALL SECTIONS and drops the excess
SILENTLY: no error, nothing on the diner's phone to say a category is missing.
A restaurant with ten or more categories simply loses its last ones. Truncating
in the sender is invisible; paging in the builder is not. `category_list` never
hands over more rows than fit, and when there are more it spends the last slot
saying so.
"""

from __future__ import annotations

from app.channels import payloads
from app.core.money import rupees
from app.models.menu import MenuCategory, MenuItem
from app.models.order import FulfilmentMode
from app.models.restaurant import Restaurant

# Reply ids this module owns. Namespaced so `is_menu_action` can recognise them
# before the router ever sees them — a router trained on language should not be
# asked to interpret `cat:breads`.
CATEGORY = "cat"
ITEM = "item"
MORE = "more"

# `SPICE` and `SPICE_LEVELS` lived here until 2026-08-29. They were one of FOUR
# copies of the same three strings — `app/catalog/intake.py`,
# `app/schemas/menu.py` (with a fourth value) and the root `agent.py` held the
# others — behind four different reply-id grammars, none derived from any
# other. A dish's questions now come from `menu_option_groups`, so the picker
# asks whatever the restaurant wrote. The vocabulary that survives is
# `app/cart/spice.py`, and it exists only to keep `OrderItem.spice` populated
# for readers that predate groups.

# One row is spent on "More categories →" whenever there is a next page, so a
# full page of real categories is one short of the hard limit.
PAGE_SIZE = payloads.MAX_LIST_ROWS


def is_menu_action(reply_id: str | None) -> bool:
    if not reply_id:
        return False
    head = reply_id.split(":", 1)[0]
    return head in (CATEGORY, ITEM, MORE)


def parse(reply_id: str) -> tuple[str, list[str]]:
    """`item:chicken_biryani` -> ("item", ["chicken_biryani"])."""
    head, _, rest = reply_id.partition(":")
    return head, rest.split(":") if rest else []


# ------------------------------------------------------------------ greeting


def welcome(
    restaurant: Restaurant,
    categories: list[MenuCategory],
    *,
    ask_mode: bool = False,
) -> list[dict]:
    """The opening: who this is, then something to tap.

    Two messages rather than one because a list message's body is capped and a
    welcome that spends it on introductions has none left for instructions.

    `ask_mode` puts "Delivery" and "Takeaway" on the first of those two
    messages. See `fulfilment_question` below for why it rides here rather than
    arriving as a message of its own.
    """
    line = " · ".join(
        part for part in (restaurant.cuisine, _hours(restaurant)) if part
    )
    body = f"Welcome to *{restaurant.name}* 👋"
    if line:
        body += f"\n\n{line}"
    body += (
        "\n\nI can show you the menu, recommend dishes, and take your order "
        "right here."
    )
    body += (
        "\n\nAre you having it delivered, or collecting it yourself?"
        if ask_mode
        else "\n\nWhat are you in the mood for?"
    )

    if ask_mode:
        # ⚠️ **THE QUESTION GOES OUT ALONE, AND THIS REVERSES §170.** The menu
        # list used to travel with it, on the argument that withholding it
        # "reintroduces exactly the cost §169 removed" — a diner who ignores
        # both buttons should be where they always were.
        #
        # That argument was written before answering the question DID anything.
        # `navigation._choose_mode` now hands back the menu the moment either
        # button is tapped, so ignoring them costs one tap rather than a turn —
        # and a diner who types "two biryanis" still reaches the cart exactly as
        # before, because the classifier never needed the list to be on screen.
        #
        # What it cost was worse than what it saved: two interactive messages
        # arrive back to back, WhatsApp gives no clue which one to engage, and
        # the menu is then sent AGAIN one tap later. The same list twice inside
        # two taps reads as the bot repeating itself. README §183.
        return [fulfilment_question(body)]

    out = [payloads.text("", body)]
    listed = category_list(restaurant, categories)
    if listed:
        out.append(listed)
    return out


def fulfilment_question(body: str) -> dict:
    """The fulfilment question, on a message that was being sent anyway.

    ⚠️ **NOT A MESSAGE OF ITS OWN, AND NOT A GATE.** README §169 settled the
    first half of this — asking as a separate message "costs every diner a turn
    to answer something they can answer by tapping what they already wanted to
    tap" — and moving the question to the greeting must not quietly reintroduce
    that cost. So the greeting's own text carries the buttons, and the menu list
    still travels with it: a diner who ignores both buttons and types "two
    biryanis" is exactly where they were before, and the cart asks them then.

    ⚠️ AND IT IS ASKED **EARLIER**, NOT LATER — which is the one direction §169
    left open. Its rule is that a fork after `CHECKOUT` is one the checkout
    Flows walk straight past; the greeting is before everything.
    """
    return payloads.buttons(
        "", body,
        [
            {"id": f"{MODE}:{DELIVERY}", "title": "Delivery"},
            {"id": f"{MODE}:{TAKEAWAY_MODE}", "title": "Takeaway"},
        ],
    )


def round_placed(
    order_code: str,
    round_paise: int,
    *,
    table_label: str,
    tab_paise: int | None,
) -> dict:
    """A table's round is with the kitchen. The bill is not due yet.

    ⚠️ **THE DELIVERY WORDING IS WRONG HERE IN TWO WAYS, WHICH IS WHY THIS
    EXISTS.** `place` otherwise says "Order X is with the kitchen — ₹462. I'll
    let you know as soon as they start cooking." On a running tab that names a
    ROUND total as though it were the bill, and promises a cooking update to
    somebody who can see the kitchen from their chair.

    ⚠️ **THE RUNNING TOTAL IS THE NUMBER THAT MATTERS, AND IT IS OPTIONAL.**
    `tab_paise` is None when the tab is off — rounds are then born
    `pending_payment`, which `sittings.OWED` excludes, so the derived tab is
    zero and a confirmation claiming "₹0 so far" would be worse than silence.
    The caller branches on the same flag `place_order` does.

    ⚠️ **AND IT CARRIES THE BUTTON THAT RE-OPENS THE MENU**, because §191 said
    that already happened and nothing did it. A table that has just eaten a
    round is the most likely diner in the product to want another one.
    """
    lines = [
        f"✅ Round *{order_code}* is with the kitchen — "
        f"{rupees(round_paise)} for this round."
    ]
    if tab_paise is not None:
        lines.append("")
        lines.append(
            f"*{table_label}* so far: {rupees(tab_paise)}. "
            "Nothing to pay yet — ask the staff for the bill when you're done "
            "and it'll come here."
        )
    return payloads.buttons(
        "",
        "\n".join(lines),
        [{"id": TABLE_MENU, "title": "Order more"}],
    )


def mode_confirmed(restaurant: Restaurant, takeaway: bool) -> dict:
    """Say the choice back, because a tap with no answer reads as a dropped tap.

    One short line rather than a re-introduction: the menu is the message after
    this one, and this exists so the diner can see WHICH button landed.
    """
    if takeaway:
        return payloads.text(
            "",
            f"Collection it is — you'll pick this up from *{restaurant.name}*, "
            "and there's no delivery charge.",
        )
    return payloads.text(
        "",
        "Delivery it is — I'll ask where to send it once your order is ready.",
    )


def _hours(restaurant: Restaurant) -> str:
    return f"open {restaurant.hours}" if restaurant.hours else ""


# -------------------------------------------------------------- the category list


def category_list(
    restaurant: Restaurant, categories: list[MenuCategory], page: int = 0
) -> dict | None:
    """Categories to tap, paged so nothing is ever silently dropped."""
    ordered = [c for c in categories if c.items]
    if not ordered:
        return None

    start = page * (PAGE_SIZE - 1)
    window = ordered[start : start + PAGE_SIZE]
    has_more = len(ordered) > start + len(window)
    if has_more:
        # Spend the last slot saying so, rather than losing a category.
        window = window[: PAGE_SIZE - 1]

    rows = [
        {
            "id": f"{CATEGORY}:{c.slug}",
            "title": c.title,
            "description": f"{len(c.items)} item{'s' if len(c.items) != 1 else ''}",
        }
        for c in window
    ]
    if has_more:
        remaining = len(ordered) - start - len(rows)
        rows.append(
            {
                "id": f"{MORE}:{page + 1}",
                "title": "More categories →",
                "description": f"{remaining} more",
            }
        )

    return payloads.list_(
        "",
        "Our Menu",
        "Browse by category, or just tell me what you feel like eating.",
        "View menu",
        [{"title": "Categories", "rows": rows}],
    )


def item_list(category: MenuCategory, items: list[MenuItem]) -> dict | None:
    """The dishes inside one category.

    Unavailable dishes are shown and labelled rather than hidden. A diner who
    remembers a dish and cannot find it assumes the menu is broken; "sold out
    today" is an answer.
    """
    if not items:
        return None

    rows = [
        {
            "id": f"{ITEM}:{item.slug}",
            "title": item.name,
            "description": _row_description(item),
        }
        for item in items[:payloads.MAX_LIST_ROWS]
    ]
    return payloads.list_(
        "",
        category.title,
        f"{len(items)} on the menu. Tap one to see it.",
        "Choose a dish",
        [{"title": category.title, "rows": rows}],
    )


def _row_description(item: MenuItem) -> str:
    price = rupees(item.price_paise)
    if not item.available:
        return f"{price} · sold out today"
    return f"{price} — {item.description}" if item.description else price


# ------------------------------------------------------------------ dish card


def dish_card(item: MenuItem) -> list[dict]:
    """A dish, with its photo if the restaurant uploaded one.

    Menus sell with pictures. `image_url` has been in Blob Storage since §16 and
    the live path never showed it, because the demo agent rendered from
    `menu.json`, which has no images.

    THE `ask_spice` BRANCH IS GONE. It asked one hardcoded question with three
    hardcoded buttons and was the only customization this system could express.
    `offer_customization` asks whatever the dish actually carries, and the image
    header rule it used moved there with it.
    """
    blurb = _blurb(item)

    if item.image_url:
        return [payloads.image("", item.image_url, blurb)]
    return [payloads.text("", blurb)]


def _blurb(item: MenuItem) -> str:
    parts = [f"*{item.name}* — {rupees(item.price_paise)}"]
    if item.description:
        parts.append(item.description)
    if not item.available:
        parts.append("_Sold out today._")
    return "\n".join(parts)


def unavailable(item: MenuItem) -> dict:
    return payloads.text(
        "", f"Sorry — *{item.name}* is sold out today. Anything else take your fancy?"
    )


# ----------------------------------------------------------------- addressing
#
# Every builder above leaves `to` empty, because a renderer should not have to
# know who it is talking to. This fills it in at the point of sending, so one
# rendered reply cannot be sent to the wrong diner by a caller that forgot.


def addressed(replies: list[dict], to: str) -> list[dict]:
    out = []
    for reply in replies:
        copy = dict(reply)
        copy["to"] = to
        out.append(copy)
    return out


# ---------------------------------------------------------------------- cart
#
# WhatsApp has no quantity stepper, and no message type that combines a list
# with per-row controls. Three buttons is the hard ceiling. So a cart that can
# be edited is necessarily two taps deep:
#
#     summary  [Place order] [Edit cart] [Add more]
#        └─ Edit cart -> a LIST of the lines
#              └─ tap a line -> [ − ] [ + ] [Remove]
#
# The alternative — one message per line, each with its own controls — puts
# three buttons and a paragraph on screen per dish, and a four-item cart
# becomes four messages. Worse the bigger the order, which is backwards.

CART = "cart"
EDIT = "edit"
LINE = "line"
INC = "inc"
DEC = "dec"
DEL = "del"
CHECKOUT = "checkout"
#: Place the order for collection. A SEPARATE ACTION FROM `CHECKOUT`, not a
#: parameter on it, because the two take different routes from here: `CHECKOUT`
#: opens a checkout Flow that asks for an address, and this one has no address
#: to ask for. One id carrying a mode would mean every handler of it deciding
#: which of the two it meant.
TAKEAWAY = "takeaway"
#: Empty the whole cart, and put it back.
#:
#: ⚠️ CLEARING DOES NOT ASK. `pipeline.py:_clear` refuses to clear without a
#: yes, and names its reason exactly: "the one operation with no cheap undo".
#: That is a statement about the undo, not about the clearing — so this path
#: builds the undo instead of inheriting the question. A confirmation costs
#: every diner who meant it a turn, to protect the few who did not; an UNDO
#: costs only the ones who were wrong, and it is the same single tap.
CLEAR = "clear"
UNDO = "undo"

#: Choose — or change — how the food is handed over: `mode:delivery`,
#: `mode:takeaway`. Sent by the greeting and by the cart, and it PLACES NOTHING.
#:
#: ⚠️ **NOT `CHECKOUT` OR `TAKEAWAY` WITH AN ARGUMENT.** Those two are the same
#: act — place this order — down two routes, and each one is final. This is the
#: question they used to carry, asked before there is anything to place: it
#: writes the answer to the cart and shows what the cart now costs. A diner who
#: taps "Takeaway" while browsing has not ordered anything.
MODE = "mode"
#: The values a `MODE` id may carry. They are `FulfilmentMode`'s own names
#: spelled out, and `app/chat/navigation.py:_mode` is where they are turned back
#: into the enum — a reply id is diner-supplied by the time it returns through
#: the webhook, so it is parsed rather than trusted.
#:
#: ⚠️ `TAKEAWAY_MODE` IS NOT `TAKEAWAY`, one line above, and they spell the same
#: word. `TAKEAWAY` is an ACTION — place this order for collection.
#: `mode:takeaway` is an ANSWER about a cart. The `FulfilmentMode` /
#: `FulfilmentModes` pair is named one letter apart for the same reason, and
#: §169 says why: an offer, an answer and an act are three things.
DELIVERY = "delivery"
TAKEAWAY_MODE = "takeaway"

#: "Show me the menu again" from a table, after a round has been placed.
#:
#: ⚠️ **§191 SAID THIS ALREADY HAPPENED AND NOTHING DID IT.** Its words were that
#: "a diner wanting a SECOND ROUND gets the Flow offered again after this one is
#: placed, which is what a round is" — and `table_flow.offer` was called from
#: exactly one place, the scan branch in `webhooks.py`. So a table could order
#: once and then had to find the sticker again. This id is the tap that closes
#: that, and `navigation.MenuNavigation` is where it lands.
#:
#: ⚠️ **NOT `MORE`, WHICH IS MENU PAGING.** That id carries a page number and
#: answers "show me the next eight dishes"; this one re-opens a Flow. One id
#: doing both would mean its handler deciding which was meant from the absence
#: of an argument.
TABLE_MENU = "tablemenu"

_CART_ACTIONS = (
    CART, EDIT, LINE, INC, DEC, DEL, CHECKOUT, TAKEAWAY, MODE, CLEAR, UNDO
)

#: Cancel a PLACED order, from the button on its payment confirmation.
#:
#: ⚠️ **DELIBERATELY NOT IN `_CART_ACTIONS`.** `navigation.py` states the rule
#: this obeys: cancelling an ORDER and emptying a CART are different acts, and
#: conflating them "would let 'cancel my order' silently discard a cart while
#: the real order stood". This id carries an order code for exactly that
#: reason — it can only ever mean one placed order, never the basket.
ORDER_CANCEL = "ordercancel"


def is_cart_action(reply_id: str | None) -> bool:
    if not reply_id:
        return False
    return reply_id.split(":", 1)[0] in _CART_ACTIONS


def order_cancel_code(reply_id: str | None) -> str | None:
    """The order code inside a cancel button's id, or None if this isn't one.

    Never raises: a reply id is diner-supplied by the time it returns through
    the webhook, and a malformed one must read as "not our button" rather than
    as an error — the same contract `recommend.decode` holds on the platform
    number.
    """
    if not reply_id:
        return None
    head, _, code = reply_id.partition(":")
    if head != ORDER_CANCEL or not code:
        return None
    return code


def order_cancel_button(order_code: str, body: str) -> dict:
    """The payment confirmation, with the one action it earns.

    ⚠️ ONE BUTTON, NOT TWO. There is no "keep it" — the diner keeping their
    order is what happens if they do nothing, and offering it would turn a
    confirmation into a question. The tap still goes through
    `plan_cancellation`'s confirmation step, so a mis-tap costs a sentence
    rather than a dinner.
    """
    from app.channels import payloads

    return payloads.buttons(
        "", body,
        [{"id": f"{ORDER_CANCEL}:{order_code}", "title": "Cancel order"}],
    )


def ordered_by(line, orderers: dict[str, str] | None) -> str:
    """" · Nihar", or nothing at all.

    ⚠️ **NOTHING IS THE COMMON CASE AND MUST STAY FREE.** Every delivery and
    collection cart in the product renders through here, and none of them has an
    `orderers` map — so this returns an empty string and the line is byte for
    byte what it always was.

    ⚠️ **PUBLIC, BECAUSE THE FLOW SCREENS NEED THE SAME SUFFIX.** Four surfaces
    render cart lines and a diner must not see names on some and not others —
    `app/chat/flow.py` and `order_flow_v3.py` import this rather than composing
    " · " themselves.

    `getattr` because half the Flow suite builds its lines with
    `SimpleNamespace` and those stubs have no `added_by_wa_id` — the same reason
    §185 kept `includes_phrase` a function of plain values rather than a method
    on `CartTotals`.
    """
    if not orderers:
        return ""
    who = orderers.get(getattr(line, "added_by_wa_id", "") or "")
    return f" · {who}" if who else ""


def cart_summary(
    lines: list,
    totals,
    *,
    modes=None,
    chosen: bool = False,
    orderers: dict[str, str] | None = None,
) -> dict:
    """The cart, with the three things anyone wants to do next.

    `lines` are `LineOut`-shaped: `.name`, `.quantity`, `.line_total_paise`,
    `.cart_item_id`, `.customizations`.

    `orderers` maps a diner's WhatsApp id to what to call them, and is only ever
    passed for a shared table (§190). ⚠️ **IT IS HOW A TABLE OF SIX READS ITS
    OWN CART**: four lines of food with nobody's name against them is a list
    nobody can check, and the diner who ordered the paneer cannot tell whether
    it is in there.

    ⚠️ **AND IT RIDES THE LINE TEXT RATHER THAN A NEW COMPONENT**, which is what
    keeps it free. The Flow's cart screen has fixed slots and republishing a
    published Flow is the one irreversible act in this repository — see §185 on
    `fee_line`. A longer string in a slot that already exists needs nothing.

    `modes` is the restaurant's `FulfilmentModes`. None means "do not offer a
    choice", which is what every caller that has no restaurant in hand wants
    and what a `delivery_only` kitchen gets anyway.

    `chosen` is `Cart.fulfilment_chosen` — whether the diner has ALREADY
    answered, at the greeting or here. It only ever matters alongside
    `FulfilmentModes.both`, and it is what stops this message asking a question
    the diner answered two taps ago. `totals.takeaway` says which way.
    """
    if not lines:
        return payloads.text(
            "", "Your cart is empty. Tell me what you fancy, or tap the menu."
        )

    body = "\n".join(
        f"• {line.quantity} × {_line_label(line)}"
        f"{ordered_by(line, orderers)} — {rupees(line.line_total_paise)}"
        for line in lines
    )
    body = f"*Your order*\n\n{body}\n\n"
    body += f"Subtotal {rupees(totals.subtotal_paise)}\n"
    if totals.tax_paise:
        # ⚠️ WORDED FROM `tax_included`, BECAUSE ON AN INCLUSIVE MENU THE
        # LINES DO NOT SUM TO THE TOTAL. The tax is already inside the
        # subtotal, so listing it as another addition invites a diner to add
        # the column up, get a bigger number than the total, and stop
        # believing the receipt.
        body += (
            f"(includes GST {rupees(totals.tax_paise)})\n"
            if totals.tax_included
            else f"Tax {rupees(totals.tax_paise)}\n"
        )
    if totals.takeaway:
        # ⚠️ STATED, NOT OMITTED. A cart with no delivery line at all reads as
        # a cart that forgot one — and the diner has just chosen collection, so
        # this is the line that confirms the choice landed.
        #
        # ⚠️ **AND IT SAYS WHICH OF THE TWO, BECAUSE `takeaway` IS NOW TRUE OF
        # BOTH (§190).** Telling somebody sitting at table 7 to "collect from
        # the restaurant" is the same class of mistake the comment above this
        # one guards against, pointing the other way: the line exists to
        # confirm what the diner chose, so it has to name what they chose.
        body += (
            "Eating in — we'll bring it to your table\n"
            if totals.mode is FulfilmentMode.dine_in
            else "Collect from the restaurant\n"
        )
    elif totals.delivery_paise:
        body += f"Delivery {rupees(totals.delivery_paise)}\n"
    elif totals.unpriced_delivery:
        # ⚠️ NOT "DELIVERY INCLUDED", AND NOT A SILENT ZERO. The kitchen charges
        # by the kilometre (README §146) and nobody has said where this is
        # going, so there is no number to print — printing the 0 would promise
        # free delivery and then bill for it at the address screen. The rate is
        # what can honestly be stated here, and stating it is also what makes
        # the charge at checkout something the diner already knew about.
        body += (
            f"Delivery {rupees(totals.delivery_per_km_paise)}/km "
            "— added once you share your address\n"
        )
    # ⚠️ NAMED AND SHOWN BEFORE THEY CONFIRM. A charge a diner meets for the
    # first time on the bill is one the RESTAURANT has to answer a complaint
    # about, and it is not even theirs.
    if totals.service_paise:
        body += f"Platform fee {rupees(totals.service_paise)}\n"
    body += f"*Total {rupees(totals.total_paise)}*"

    if not totals.meets_minimum:
        short = totals.minimum_paise - totals.subtotal_paise
        body += (
            f"\n\n_{rupees(short)} more to reach the "
            f"{rupees(totals.minimum_paise)} minimum._"
        )
        # No "Place order" below the minimum — there is nothing it could do.
        # The add-items list beside this message is the way forward.
        buttons = []
    else:
        # ⚠️ NO "EDIT CART". Editing moved INSIDE the checkout flow, which opens
        # on its cart screen — so it would be a second door to a room "Place
        # order" already walks through. Quantities, options and the address are
        # all answered in the one form.
        # ⚠️ **THE CHOICE IS THE BUTTON, NOT A QUESTION BEFORE IT.** Asking
        # "delivery or collection?" as its own message would cost every diner a
        # turn and a round trip to answer something they can answer by tapping
        # the thing they already wanted to tap. Two labelled buttons say it in
        # the message that was being sent anyway.
        #
        # ⚠️ AND NOTHING LATER THAN THIS CAN ASK IT. `webhooks._send_address`
        # picks a checkout Flow the moment `CHECKOUT` is tapped, so a fork any
        # later is a fork the Flow surfaces walk straight past. EARLIER is
        # fine, and since §170 the greeting asks too — `chosen` below is how
        # this message knows the answer is already in.
        #
        # Three buttons is WhatsApp's ceiling, and "Refresh order" below takes
        # the third — so a kitchen offering both modes has room for exactly
        # these two and nothing else.
        from app.models.restaurant import FulfilmentModes

        if totals.mode is FulfilmentMode.dine_in:
            # ⚠️ **NO MODE SWITCH AT A TABLE, AND NOT BECAUSE IT WOULD BE
            # UNTIDY.** The two buttons below let a diner undo a choice they
            # made while browsing, which is right when the choice was a tap.
            # Dine-in was not chosen by a tap — it was established by scanning
            # the sticker on the table they are sitting at — so "Deliver
            # instead" offers to send their dinner to an address they have not
            # given, from a cart their friends are also adding to. The way out
            # of a sitting is the staff closing it, not a button on one diner's
            # cart.
            buttons = [{"id": TAKEAWAY, "title": "Place order"}]
        elif modes is FulfilmentModes.both and chosen:
            # ⚠️ ANSWERED ALREADY — SO THIS CONFIRMS IT, IT DOES NOT RE-ASK.
            # The diner chose at the greeting (or on an earlier cart), the bill
            # above is already priced that way, and two mode buttons here would
            # read as though the choice had not registered.
            #
            # The switch is the second button rather than nothing, because a
            # choice made while browsing is one a diner must be able to undo
            # without emptying their cart — the same argument §108 makes for
            # offering Undo instead of a confirmation. It changes the mode and
            # re-prices; it does not place anything.
            buttons = (
                [
                    {"id": TAKEAWAY, "title": "Place order"},
                    {"id": f"{MODE}:{DELIVERY}", "title": "Deliver instead"},
                ]
                if totals.takeaway
                else [
                    {"id": CHECKOUT, "title": "Place order"},
                    {"id": f"{MODE}:{TAKEAWAY_MODE}", "title": "Collect instead"},
                ]
            )
        elif modes is FulfilmentModes.both:
            buttons = [
                {"id": CHECKOUT, "title": "Deliver to me"},
                {"id": TAKEAWAY, "title": "I'll collect"},
            ]
        elif modes is FulfilmentModes.takeaway_only:
            # No choice to offer, so it reads exactly as it did before — the
            # difference is where the tap goes, not what the diner sees.
            buttons = [{"id": TAKEAWAY, "title": "Place order"}]
        else:
            buttons = [{"id": CHECKOUT, "title": "Place order"}]

    # ⚠️ ALWAYS PRESENT, INCLUDING BELOW THE MINIMUM — which is precisely where
    # a diner is most likely to want it. Starting over is the one action whose
    # availability must not depend on the cart being in a good state, because
    # the reason somebody reaches for it is that it is not.
    #
    # Destructive and UNCONFIRMED, because `CartNavigation.clear` offers an
    # Undo — see §108. The whole argument for dropping the confirmation is that
    # a mis-tap costs one tap to reverse, and that argument only holds while
    # the undo is actually offered on the message this produces.
    buttons.append({"id": CLEAR, "title": "Refresh order"})

    # ⚠️ NO "ADD MORE" BUTTON, AND THAT IS THE POINT. It cost a whole diner
    # turn that added nothing: tap it, wait, get a menu, then choose. The
    # dishes now ride along in `add_items_list` as a second message, so
    # choosing one is a tap on a list rather than a round trip — and `CHECKOUT`
    # stays a one-tap button, which a list row could never be.
    #
    # A buttons payload with an EMPTY action is rejected by Meta, so below the
    # minimum this is plain text and the list beside it is the way on.
    if not buttons:
        return payloads.text("", body)
    return payloads.buttons("", body, buttons)


#: What the "add items" list calls its section, per `most_ordered`'s basis.
#:
#: ⚠️ THE WORDING IS CHOSEN BY THE EVIDENCE, NOT BY THE DEVELOPER. `composer.py`
#: sets the rule this obeys: the `popular` column is the kitchen's own label and
#: is never proof that anyone ordered anything. Only a `recent` or `all_time`
#: basis has earned a sentence about what people order, so only those two get
#: one here.
_BASIS_TITLE = {
    "recent": "Ordered most this month",
    "all_time": "Ordered most here",
    "none": "More on the menu",
}


def add_items_list(items: list, basis: str = "none") -> dict | None:
    """The dishes, tappable, as a companion to the order summary.

    Returns None when there is nothing to offer, so the caller sends one
    message rather than an empty second one.

    A LIST AND NOT BUTTONS because three buttons cannot hold a menu, and a
    SEPARATE MESSAGE because WhatsApp allows a message to carry buttons or a
    list and never both — putting these rows on the summary itself would have
    demoted "Place order" from a one-tap button to the second tap of a list.
    """
    rows = [
        {
            "id": f"{ITEM}:{item.slug}",
            "title": item.name,
            "description": _row_description(item),
        }
        for item in items[:payloads.MAX_LIST_ROWS]
    ]
    if not rows:
        return None
    return payloads.list_(
        "",
        "Add to your order",
        "Anything else? Tap a dish to add it.",
        "Add items",
        [{"title": _BASIS_TITLE.get(basis, _BASIS_TITLE["none"]), "rows": rows}],
    )


def _line_label(line) -> str:
    spice = (line.customizations or {}).get("spice")
    return f"{line.name} ({spice})" if spice else line.name


def cart_line_list(lines: list) -> dict:
    """Which line to edit. A list, because there can be more than three."""
    rows = [
        {
            "id": f"{LINE}:{line.cart_item_id}",
            "title": _line_label(line),
            "description": f"{line.quantity} × {rupees(line.unit_price_paise)}"
            f" = {rupees(line.line_total_paise)}",
        }
        for line in lines[:payloads.MAX_LIST_ROWS]
    ]
    # Last, in its own section, and only worth a row when there is more than
    # one line — clearing a single-item cart is what `Remove` already does, and
    # a second way to do the same thing is just a way to pick the wrong one.
    sections = [{"title": "In your cart", "rows": rows}]
    if len(lines) > 1:
        sections.append({
            "title": "Start again",
            "rows": [{
                "id": CLEAR,
                "title": "Clear everything",
                "description": f"Empty all {len(lines)} items — you can undo it",
            }],
        })
    return payloads.list_(
        "",
        "Edit your order",
        "Tap an item to change how many you want, or remove it.",
        "Choose item",
        sections,
    )


def cart_cleared(removed: int, cart_id: int) -> dict:
    """What a cleared cart says, with the way back.

    The undo is the whole design. It is offered ONCE, on the message that
    reports the clearing, because that is the moment a mistake is realised —
    and because the next thing the diner adds starts a new cart, after which
    there is nothing coherent to put back.
    """
    return payloads.buttons(
        "",
        f"Cleared — {removed} item{'' if removed == 1 else 's'} removed."
        "\n\nTapped that by mistake?",
        [{"id": f"{UNDO}:{cart_id}", "title": "Undo"}],
    )


def nothing_to_undo() -> dict:
    return payloads.text(
        "", "That order is gone for good — you've already started a new one."
    )


def line_controls(line, totals) -> dict:
    """The stepper. Re-sent after every tap, so + can be pressed repeatedly.

    Showing the running total here matters: the alternative is tapping + four
    times and having to go back to the summary to find out what it costs.
    """
    return payloads.buttons(
        "",
        f"*{_line_label(line)}*\n"
        f"{line.quantity} × {rupees(line.unit_price_paise)}"
        f" = {rupees(line.line_total_paise)}\n\n"
        f"Order total {rupees(totals.total_paise)}",
        [
            {"id": f"{DEC}:{line.cart_item_id}", "title": "➖ One less"},
            {"id": f"{INC}:{line.cart_item_id}", "title": "➕ One more"},
            {"id": f"{DEL}:{line.cart_item_id}", "title": "🗑 Remove"},
        ],
    )


# ------------------------------------------------------------------ address
#
# WHY CHECKOUT GREW A STEP. Until 2026-08-29 an order carried no delivery
# address at all — see `app/models/address.py`. The address is asked for at the
# last possible moment, after the cart is settled and the minimum is met,
# because asking earlier means asking people who never order.
#
# TAPPED, NOT TYPED, WHENEVER WE ALREADY KNOW. A returning diner should not
# retype their address to order the same biryani again, and they must still be
# able to send it somewhere else. That is one tap for the common case and one
# tap to escape it, which is why the confirm step exists rather than the order
# silently going to wherever it went last time.

ADDR = "addr"

#: `addr:use:<id>` — deliver to a saved address.
ADDR_USE = "use"
#: `addr:new` — I want to send it somewhere else.
ADDR_NEW = "new"
#: `addr:pick:<n>` — the nth of Google's suggestions.
ADDR_PICK = "pick"
#: `addr:pick:raw` — no longer offered on any list sent after this deploy, but
#: kept as a recognised value so a tap on an already-sent list (one message
#: old, from before the deploy) still gets a sensible answer instead of an
#: unmatched id: `AddressNavigation._picked` treats it as "not a resolution",
#: same as an unrecognised index, and re-prompts rather than placing an order
#: with no coordinates.
ADDR_RAW = "raw"

#: `addr:fee_ok` / `addr:fee_no` — the answer to "delivery is more than we
#: showed you; still send it?".
#:
#: UNDER THE `addr:` PREFIX ON PURPOSE, so `is_address_action` already routes
#: them and no webhook learns a fourth button family. It belongs there by
#: meaning too: the fee is a consequence of the address, it is minted by
#: `AddressNavigation`, and both answers lead back into the same
#: address-or-place decision.
ADDR_FEE_OK = "fee_ok"
ADDR_FEE_NO = "fee_no"


def is_address_action(reply_id: str | None) -> bool:
    if not reply_id:
        return False
    return reply_id.split(":", 1)[0] == ADDR


def _address_title(address) -> str:
    """What the diner reads on the button or row.

    `label` when they have named the place, otherwise the address itself
    clipped — which `payloads` does anyway, but doing it here keeps the
    fallback visible next to the reason for it.
    """
    return address.label or address.raw


def _policy_line() -> str:
    """The terms and privacy link, for the checkout paths that are not the Flow.

    ⚠️ THE CART FLOW IS NOT THE ONLY WAY A DINER CHECKS OUT, AND UNTIL THIS
    EXISTED IT WAS THE ONLY WAY THEY SAW THE POLICIES. `CartFlow.offer()`
    returns `None` for four reasons — no flow id, an empty cart, more lines than
    `MAX_LINES`, a failed send (README §68) — and every one of them drops to
    this chat path, where the diner was asked for an address and then had an
    order placed without the terms or the privacy policy appearing anywhere.
    Which document a diner had seen depended on whether a Meta provisioning call
    had succeeded weeks earlier.

    ⚠️ ACCEPTANCE BY PLACING THE ORDER, NOT BY A TICK, AND ONLY FOR THE TERMS.
    A chat message has no checkbox. That is fine for terms of service — the
    customer terms say in as many words that submitting the order is the
    acceptance — and it is NOT fine for the cross-restaurant taste permission,
    which DPDP requires to be specific, unbundled and affirmative. So the taste
    consent stays on the Flow's own tick and remains ungranted on this path.
    `flow.read_address` fails closed for the same reason; do not "fix" this by
    defaulting it to true here.

    The link is `policy_link()`, so it is the same document the Flow opens.

    ⚠️ A SENTENCE, NOT A SEPARATE PARAGRAPH, because it cannot be one.
    `payloads.clip` collapses all whitespace on every body it builds — a
    deliberate rule its docstring explains, since a newline inside a list row
    renders as a broken row — so a `\n\n` here would arrive as a single space
    and only mislead the next person into thinking there is a blank line.
    """
    from app.legal import policy_link

    return f" Placing the order means you accept our terms and privacy policy: {policy_link()}"


def ask_for_address(saved: list) -> dict:
    """Where should this go? The shape depends on how much we already know.

    THREE SHAPES, NOT ONE, and the split is WhatsApp's rather than a
    preference: reply buttons cap at three and cannot carry an address line
    legibly, while a list needs somewhere to put a title. So:

      nothing saved   -> a plain question. There is nothing to tap.
      one saved       -> two buttons: use it, or send somewhere else.
      several saved   -> a list, most recently used first, with an escape row.

    The escape row is present in every shape that has any rows at all. An
    address book with no way to add to it is the failure this whole step exists
    to avoid.
    """
    if not saved:
        return payloads.text(
            "",
            "Where should we deliver this?\n\n"
            "Send me the full address — flat or house number, street, area, "
            "and a landmark if there is one." + _policy_line(),
        )

    if len(saved) == 1:
        only = saved[0]
        return payloads.buttons(
            "",
            f"Deliver to:\n\n*{_address_title(only)}*\n{only.line}"
            + _policy_line(),
            [
                {"id": f"{ADDR}:{ADDR_USE}:{only.id}", "title": "Yes, deliver here"},
                {"id": f"{ADDR}:{ADDR_NEW}", "title": "Somewhere else"},
            ],
        )

    rows = [
        {
            "id": f"{ADDR}:{ADDR_USE}:{address.id}",
            "title": _address_title(address),
            "description": address.line,
        }
        for address in saved[: payloads.MAX_LIST_ROWS - 1]
    ]
    rows.append(
        {
            "id": f"{ADDR}:{ADDR_NEW}",
            "title": "Somewhere else",
            "description": "Send a new address",
        }
    )
    return payloads.list_(
        "",
        "Delivery address",
        "Where should we send this order?" + _policy_line(),
        "Choose address",
        [{"title": "Your addresses", "rows": rows}],
    )


def address_not_understood() -> dict:
    """The answer was too short to be an address.

    Says what is missing rather than repeating the question. A diner who typed
    "home" has answered a question we did not ask, and telling them "that's too
    short" without saying what a good answer looks like earns a second "home".
    """
    return payloads.text(
        "",
        "I need a bit more than that to find you — flat or house number, "
        "street and area at least.\n\n"
        "For example: _Flat 402, Sai Residency, Road No 5, Banjara Hills_",
    )


def confirm_address(typed: str, suggestions: list) -> dict:
    """Which of these did you mean? A list, because there can be several.

    NO "USE WHAT I TYPED" ROW. Every NOKVO order now carries a geocoded
    address, so this list offers only what Google can put on a map. A diner
    who wants none of these retypes with more detail instead — see
    `address_not_verified` — rather than keeping ungeocoded text on the order.

    Ordered as Google ranked them, because the results are biased towards the
    restaurant and the top one is usually right — but never auto-selected. A
    tap is cheap; food at the wrong address is not.
    """
    rows = [
        {
            "id": f"{ADDR}:{ADDR_PICK}:{index}",
            "title": suggestion.title,
            "description": suggestion.subtitle,
        }
        for index, suggestion in enumerate(suggestions[: payloads.MAX_LIST_ROWS])
    ]
    return payloads.list_(
        "",
        "Confirm your address",
        f"I found these near the restaurant. Which one is yours?\n\n_You typed: "
        f"{typed}_",
        "Choose address",
        [{"title": "Did you mean", "rows": rows}],
    )


def address_not_verified() -> dict:
    """Google could not put this on a map — no key configured, an outage, or a
    lane it has never heard of. The diner is asked to retype rather than
    having their exact words silently accepted with no coordinates: every
    WhatsApp order now carries a geocoded address, which is the point of this
    screen, so there is no verbatim fallback left to fall back to.
    """
    return payloads.text(
        "",
        "I couldn't find that address on the map. Try adding the street name "
        "or a nearby landmark, and I'll look again.\n\n"
        "For example: _Flat 402, Sai Residency, Road No 5, Banjara Hills_",
    )


def too_far_to_deliver(restaurant, distance_km: float) -> dict:
    """We cannot get there — said before the order exists, not after.

    NAMES BOTH NUMBERS. "We don't deliver there" invites an argument; "that's
    14 km away and we deliver up to 8" is a fact a diner can act on, by giving
    a nearer address or by not waiting. This is `RejectionReason.cannot_deliver`
    arriving as a refusal instead of as a kitchen's discovery an hour later.
    """
    return payloads.buttons(
        "",
        f"That address is about {distance_km:g} km away, and {restaurant.name} "
        f"delivers up to {restaurant.delivery_radius_km:g} km.\n\n"
        "Nothing has been ordered — your cart is still here if you have "
        "somewhere closer.",
        [{"id": f"{ADDR}:{ADDR_NEW}", "title": "Try another address"}],
    )


def confirm_higher_delivery(
    shown_paise: int, quoted_paise: int, minutes: int = 0,
    *, total_paise: int | None = None,
) -> dict:
    """Delivery costs more than the cart said. Asked once, then placed.

    ⚠️ ONLY WHEN IT WENT UP. A quote that comes back LOWER is applied silently,
    because interrupting someone to tell them they are paying less is a worse
    experience and there is nothing for them to decide. The asymmetry is
    deliberate and is the whole rule: a diner is never billed more than the
    number they last saw without saying yes to it.

    NAMES BOTH NUMBERS AND THE DIFFERENCE, the way `too_far_to_deliver` names
    both distances. "Delivery is now ₹94" invites a question; "₹39 as shown,
    ₹94 to your address — ₹55 more" is a fact somebody can act on.

    ⚠️ AND NAMES THE NEW TOTAL, WHICH IT USED NOT TO. The button under this
    message says "Place order", so this is the last thing a diner reads before
    money moves — and it named a delivery delta rather than what they would
    pay. The recomputed total only appeared AFTER the order existed, in the
    confirmation. A final confirmation that does not state the amount being
    confirmed is not one.

    `total_paise` is optional so a caller that genuinely cannot recompute still
    gets the old sentence rather than a wrong number — but every caller in this
    application can, because `CartService.calculate_totals` takes the quote as
    an override.
    """
    difference = max(0, quoted_paise - shown_paise)
    eta = f"\n\nAbout {minutes} minutes to you." if minutes else ""
    payable = (
        f"\n\nThat makes it {rupees(total_paise)} in total."
        if total_paise is not None
        else ""
    )
    return payloads.buttons(
        "",
        f"Delivery to that address is {rupees(quoted_paise)}, not the "
        f"{rupees(shown_paise)} shown — {rupees(difference)} more.{payable}{eta}\n\n"
        "Nothing has been ordered yet.",
        [
            {"id": f"{ADDR}:{ADDR_FEE_OK}", "title": "Place order"},
            {"id": f"{ADDR}:{ADDR_FEE_NO}", "title": "Try another address"},
        ],
    )


def confirm_distance_fee(
    fee_paise: int, distance_km: float, per_km_paise: int,
    *, total_paise: int | None = None,
) -> dict:
    """What the kitchen's own rider costs to THIS address. Asked once, then placed.

    ⚠️ IT IS NOT `confirm_higher_delivery` WITH DIFFERENT WORDS, AND THE
    DIFFERENCE IS WHAT IT COMPARES AGAINST. That one exists because a courier
    came back dearer than the number a diner had already read, so it names the
    gap: "₹39 as shown, ₹94 to your address". There is no such gap here — the
    cart never showed a delivery figure at all, because a per-kilometre fee has
    nothing to show until an address exists (README §146). Saying "₹34, not the
    ₹0 shown — ₹34 more" would invent a broken promise to apologise for.

    So it states the arithmetic instead: the distance, the rate, the fee, and
    the total they are about to pay. Every one of those is checkable — the rate
    is on the restaurant's own settings and the distance is a straight line on a
    map — which is the property a quote never had.

    ⚠️ AND IT NAMES THE NEW TOTAL, for the same reason `confirm_higher_delivery`
    does: the button under this says "Place order", so this is the last thing
    read before money moves, and a final confirmation that does not state the
    amount being confirmed is not one.
    """
    payable = (
        f"\n\nThat makes it {rupees(total_paise)} in total."
        if total_paise is not None
        else ""
    )
    return payloads.buttons(
        "",
        f"Delivery to that address is {rupees(fee_paise)} — "
        f"{distance_km:g} km at {rupees(per_km_paise)}/km.{payable}\n\n"
        "Nothing has been ordered yet.",
        [
            {"id": f"{ADDR}:{ADDR_FEE_OK}", "title": "Place order"},
            {"id": f"{ADDR}:{ADDR_FEE_NO}", "title": "Try another address"},
        ],
    )


# ------------------------------------------------------- customizations
#
# WHAT REPLACED THE SPICE PICKER. `dish_card(ask_spice=True)` asked one
# hardcoded question with three hardcoded buttons, and it was the only
# customization this system could express. A dish now carries its own groups
# (`app/models/menu_option.py`), so the question is whatever the restaurant
# wrote and the answer surface has to be chosen rather than assumed.

OPT = "opt"

#: `opt:go:<item slug>` — open the customization flow for this dish.
OPT_GO = "go"
#: `opt:asis:<item slug>` — add it with the restaurant's defaults. Offered ONLY
#: when every group is optional; a required group means there is nothing to
#: default to and the diner has to look.
OPT_ASIS = "asis"
#: `opt:pick:<group id>:<option id>` — one answer, from the button fallback.
OPT_PICK = "pick"


def is_option_action(reply_id: str | None) -> bool:
    if not reply_id:
        return False
    return reply_id.split(":", 1)[0] == OPT


def offer_customization(item, groups: list, *, can_skip: bool) -> list[dict]:
    """Ask whether to customize, before anything reaches the cart.

    THE DISH IS NOT ADDED YET, which is the rule `MenuNavigation._item` has
    always followed: "a customizable dish is SHOWN and asked about; it is not
    added until … so a diner who abandons the question does not end up with a
    line they never confirmed."

    `can_skip` is false when any group is required. There is then no "as it
    comes" button, because there is nothing coherent to add — which is what
    "required" was chosen to mean.
    """
    questions = ", ".join(g.title for g in groups[:3])
    body = f"*{item.name}* — {rupees(item.price_paise)}"
    if item.description:
        body += f"\n{item.description}"
    body += f"\n\nThis one lets you choose: {questions}."

    buttons = [{"id": f"{OPT}:{OPT_GO}:{item.slug}", "title": "Choose options"}]
    if can_skip:
        buttons.append({"id": f"{OPT}:{OPT_ASIS}:{item.slug}", "title": "As it comes"})
    buttons.append({"id": f"{MORE}:0", "title": "See menu"})

    # A LIST, like `dish_card`. Every navigation handler returns `list[dict]`
    # and `_send_all` iterates it; returning the bare payload made `replies[0]`
    # a KeyError on the first character of a dict.
    return [
        payloads.buttons(
            "",
            body,
            buttons,
            # An image header REPLACES the text one, so only set a title when
            # there is no photo — otherwise the dish name appears twice. Moved
            # here with the rest of `dish_card(ask_spice=True)`.
            header=None if item.image_url else item.name,
            header_image=item.image_url,
        )
    ]


def option_picker(item, group, *, prefix: str = OPT) -> dict:
    """One group, as buttons or a list. The fallback when a Flow cannot be sent.

    ⚠️ THIS PATH IS NOT DECORATION. A Flow can fail at SEND time — Meta answers
    `(#139000) Blocked by Integrity` on a WABA not cleared for Flows, after the
    surface was already chosen — and a WABA may have no `customize_flow_id` at
    all. Without this the diner taps "Choose options" and gets silence.

    `prefix` exists because the catalog flow owns its own reply-id vocabulary —
    it answers a line ALREADY in the cart and has to remove-and-re-add rather
    than add, so its taps go to a different handler. One renderer, two prefixes,
    rather than two renderers that drift.

    ONE GROUP PER MESSAGE, because three buttons is WhatsApp's hard ceiling and
    a list needs a title. Multi-select degrades to picking one: a diner who
    wants two sauces through this path gets one, which is worse than the Flow
    and better than nothing. `app/catalog/intake.py` already chains questions
    this way for spice, one dish at a time.
    """
    available = [o for o in group.options if o.available]
    body = f"*{item.name}* — {group.title}"

    if len(available) <= payloads.MAX_BUTTONS:
        return payloads.buttons(
            "",
            body,
            [
                {
                    "id": f"{prefix}:{OPT_PICK}:{group.id}:{option.id}",
                    "title": _option_title(option),
                }
                for option in available
            ],
        )

    return payloads.list_(
        "",
        group.title,
        body,
        "Choose",
        [
            {
                "title": group.title,
                "rows": [
                    {
                        "id": f"{prefix}:{OPT_PICK}:{group.id}:{option.id}",
                        "title": _option_title(option),
                    }
                    for option in available[: payloads.MAX_LIST_ROWS]
                ],
            }
        ],
    )


def _option_title(option) -> str:
    """The price rides the label, exactly as it does inside the Flow.

    Built server-side from `menu_options.price_delta_paise`; the tap carries an
    id and nothing else.
    """
    from app.chat.customize import option_label

    return option_label(option)
