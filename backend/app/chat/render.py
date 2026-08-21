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
from app.models.restaurant import Restaurant

# Reply ids this module owns. Namespaced so `is_menu_action` can recognise them
# before the router ever sees them — a router trained on language should not be
# asked to interpret `cat:breads`.
CATEGORY = "cat"
ITEM = "item"
MORE = "more"
SPICE = "spice"

SPICE_LEVELS = ("mild", "medium", "hot")

# One row is spent on "More categories →" whenever there is a next page, so a
# full page of real categories is one short of the hard limit.
PAGE_SIZE = payloads.MAX_LIST_ROWS


def is_menu_action(reply_id: str | None) -> bool:
    if not reply_id:
        return False
    head = reply_id.split(":", 1)[0]
    return head in (CATEGORY, ITEM, MORE, SPICE)


def parse(reply_id: str) -> tuple[str, list[str]]:
    """`item:chicken_biryani` -> ("item", ["chicken_biryani"])."""
    head, _, rest = reply_id.partition(":")
    return head, rest.split(":") if rest else []


# ------------------------------------------------------------------ greeting


def welcome(restaurant: Restaurant, categories: list[MenuCategory]) -> list[dict]:
    """The opening: who this is, then something to tap.

    Two messages rather than one because a list message's body is capped and a
    welcome that spends it on introductions has none left for instructions.
    """
    line = " · ".join(
        part for part in (restaurant.cuisine, _hours(restaurant)) if part
    )
    body = f"Welcome to *{restaurant.name}* 👋"
    if line:
        body += f"\n\n{line}"
    body += (
        "\n\nI can show you the menu, recommend dishes, and take your order "
        "right here.\n\nWhat are you in the mood for?"
    )

    out = [payloads.text("", body)]
    listed = category_list(restaurant, categories)
    if listed:
        out.append(listed)
    return out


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


def dish_card(item: MenuItem, *, ask_spice: bool) -> list[dict]:
    """A dish, with its photo if the restaurant uploaded one.

    Menus sell with pictures. `image_url` has been in Blob Storage since §16 and
    the live path never showed it, because the demo agent rendered from
    `menu.json`, which has no images.
    """
    blurb = _blurb(item)

    if ask_spice:
        message = payloads.buttons(
            "",
            f"{blurb}\n\nHow spicy would you like it?",
            [
                {"id": f"{SPICE}:{item.slug}:{level}", "title": level.title()}
                for level in SPICE_LEVELS
            ],
            # An image header REPLACES the text one, so only set a title when
            # there is no photo — otherwise the dish name appears twice.
            header=None if item.image_url else item.name,
            header_image=item.image_url,
        )
        return [message]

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

_CART_ACTIONS = (CART, EDIT, LINE, INC, DEC, DEL, CHECKOUT)


def is_cart_action(reply_id: str | None) -> bool:
    if not reply_id:
        return False
    return reply_id.split(":", 1)[0] in _CART_ACTIONS


def cart_summary(lines: list, totals) -> dict:
    """The cart, with the three things anyone wants to do next.

    `lines` are `LineOut`-shaped: `.name`, `.quantity`, `.line_total_paise`,
    `.cart_item_id`, `.customizations`.
    """
    if not lines:
        return payloads.text(
            "", "Your cart is empty. Tell me what you fancy, or tap the menu."
        )

    body = "\n".join(
        f"• {line.quantity} × {_line_label(line)} — {rupees(line.line_total_paise)}"
        for line in lines
    )
    body = f"*Your order*\n\n{body}\n\n"
    body += f"Subtotal {rupees(totals.subtotal_paise)}\n"
    if totals.tax_paise:
        body += f"Tax {rupees(totals.tax_paise)}\n"
    if totals.delivery_paise:
        body += f"Delivery {rupees(totals.delivery_paise)}\n"
    body += f"*Total {rupees(totals.total_paise)}*"

    if not totals.meets_minimum:
        short = totals.minimum_paise - totals.subtotal_paise
        body += (
            f"\n\n_{rupees(short)} more to reach the "
            f"{rupees(totals.minimum_paise)} minimum._"
        )
        buttons = [
            {"id": f"{MORE}:0", "title": "Add more"},
            {"id": EDIT, "title": "Edit cart"},
        ]
    else:
        buttons = [
            {"id": CHECKOUT, "title": "Place order"},
            {"id": EDIT, "title": "Edit cart"},
            {"id": f"{MORE}:0", "title": "Add more"},
        ]

    return payloads.buttons("", body, buttons)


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
    return payloads.list_(
        "",
        "Edit your order",
        "Tap an item to change how many you want, or remove it.",
        "Choose item",
        [{"title": "In your cart", "rows": rows}],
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
