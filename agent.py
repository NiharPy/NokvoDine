"""
NOKVO Dine restaurant agent.

Architecture principle: the model interprets language, code decides facts.
Prices, cart maths, taxes, delivery fees, and order creation are deterministic
here and never routed through an LLM.

handle() returns a list of outbound message dicts instead of sending them, so
the full conversation is testable offline. webhook.py does the dispatching.

Session state is in-process. Production uses Redis, keyed
tenant:restaurant_id:customer_id — see the storage architecture.
"""

import json
import os
import re
import time
from pathlib import Path

import nokvo_client

MENU = json.loads((Path(__file__).parent / "menu.json").read_text())

# customer wa_id -> session. Redis in production.
SESSIONS = {}
OPTED_OUT = set()

SPICE_LEVELS = ("mild", "medium", "hot")

# WhatsApp's cap on rows in one interactive list.
#
# Duplicated from `whatsapp_api.MAX_LIST_ROWS` rather than imported, for the
# reason `app/chat/options.py` duplicates the same numbers: this module returns
# message dicts and knows nothing about sending them — `webhook.py` owns that
# boundary — so importing the sender here would couple the two. What matters is
# that the numbers stay in step, because `send_list` truncates past this
# SILENTLY. A list built here with eleven rows arrives with ten and nothing
# says which one went missing.
MAX_LIST_ROWS = 10


# ---------------------------------------------------------------- money
# Integer paise throughout. Never floats — rounding errors on a bill are a
# support ticket and a trust problem.

def rupees(paise):
    whole, frac = divmod(paise, 100)
    return f"₹{whole:,}" if frac == 0 else f"₹{whole:,}.{frac:02d}"


def all_items():
    for cat in MENU["categories"]:
        for item in cat["items"]:
            yield cat, item


def find_item(item_id):
    for _, item in all_items():
        if item["id"] == item_id:
            return item
    return None


def session(wa_id):
    return SESSIONS.setdefault(
        wa_id,
        {"cart": [], "totals": None, "stage": "new", "pending": None,
         "last_shown": []},
    )


# ---------------------------------------------------------------- cart
#
# The cart used to live in `sess["cart"]` and the arithmetic used to live in
# `cart_totals` below. Both are gone. Cart state is now rows in Postgres owned
# by `backend/app/cart/service.py`, and every number shown to a diner comes from
# there — because a cart in process memory is lost on restart, invisible to a
# second replica, and a second implementation of pricing that will eventually
# disagree with the first.
#
# What remains here is a CACHE of the server's answer, kept in the session so
# the presentation code below can stay synchronous. It is refreshed from every
# API response and is never the thing that decides anything.

RESTAURANT_SLUG = MENU["restaurant_id"]

# ---------------------------------------------------------------- live menu
# `menu.json` seeds the database and then stops being the truth. Tags and dish
# photos only exist in Postgres, and a price or availability edited in the
# console never reached a diner while this file rendered from disk.
#
# Cached rather than fetched per message: the menu changes when a restaurant
# edits it, not between two messages in a conversation, and a lookup on every
# render would add a round trip to every reply. A short TTL means a console edit
# shows up within a minute without anyone restarting anything.
_MENU_TTL_SECONDS = 60
_live_menu = {"fetched_at": 0.0, "by_slug": {}}


def live_item(item_id):
    """Live fields for a dish — tags, photo, current price — or {} if unknown.

    Returns empty rather than raising: a menu lookup failing should cost a photo
    and some tags, never the diner's reply. `menu.json` still supplies name and
    price, so the conversation degrades in appearance only.
    """
    now = time.time()
    if now - _live_menu["fetched_at"] > _MENU_TTL_SECONDS:
        try:
            payload = nokvo_client.get_menu(RESTAURANT_SLUG)
            _live_menu["by_slug"] = {
                i["slug"]: i
                for c in payload.get("categories", [])
                for i in c.get("items", [])
            }
            _live_menu["fetched_at"] = now
        except Exception:  # noqa: BLE001 — see docstring
            _live_menu["fetched_at"] = now  # do not hammer a failing backend
    return _live_menu["by_slug"].get(item_id, {})


def tag_line(item_id):
    """The restaurant's descriptive tags, as a short readable line."""
    tags = live_item(item_id).get("tags") or []
    return " · ".join(tags[:4])


# ------------------------------------------------------------- what sells
# Ranked from real order lines in Postgres. Until this existed, `recommend()`
# printed "Here's what people order most:" above a list sorted by the `popular`
# boolean out of `menu.json` — a claim about customer behaviour backed by a
# field a restaurant typed in by hand.
#
# Cached like the menu, but for longer: a menu changes when someone edits it,
# and popularity changes over days. Five minutes keeps the aggregate off the
# reply path almost always while still moving within one service.
_POPULAR_TTL_SECONDS = 300
_popular = {"fetched_at": 0.0, "basis": "none", "items": []}


def popular_picks(limit=5):
    """`(basis, items)` — the dishes people order most, or no claim at all.

    `basis` decides the WORDING, and that is the point of returning it:
    "recent" and "all_time" support a sentence about customers, "none" does
    not. See `_POPULAR_LEAD`.

    Returns `("none", [])` on any failure, for the same reason `live_item`
    returns `{}`: a ranking that cannot be fetched should cost a better
    ordering, never the diner's reply.
    """
    now = time.time()
    if now - _popular["fetched_at"] > _POPULAR_TTL_SECONDS:
        try:
            payload = nokvo_client.get_popular(RESTAURANT_SLUG, limit=MAX_LIST_ROWS)
            _popular["basis"] = payload.get("basis") or "none"
            _popular["items"] = payload.get("items") or []
        except Exception:  # noqa: BLE001 — see docstring
            _popular["basis"], _popular["items"] = "none", []
        # Bumped even on failure, so a broken backend is not hammered once per
        # message.
        _popular["fetched_at"] = now

    items = _popular["items"][:limit]
    return (_popular["basis"] if items else "none"), items


def _sync(sess, payload):
    """Adopt the server's view of the cart. The only way `sess["cart"]` changes."""
    cart = (payload or {}).get("cart") or {}
    sess["cart"] = [
        {
            "cart_item_id": line["cart_item_id"],
            "item_id": line["menu_item_id"],
            "name": line["name"],
            "price_paise": line["unit_price_paise"],
            "qty": line["quantity"],
            "spice": (line.get("customizations") or {}).get("spice"),
        }
        for line in cart.get("items", [])
    ]
    totals = cart.get("totals") or {}
    sess["totals"] = {
        "subtotal": totals.get("subtotal_paise", 0),
        "tax": totals.get("tax_paise", 0),
        "delivery": totals.get("delivery_paise", 0),
        # The kitchen's rate per kilometre, when the server is charging by
        # distance and this cart has no address to measure to (README §146).
        # Carried, not computed: this process does no arithmetic on money.
        "delivery_per_km": totals.get("delivery_per_km_paise"),
        "total": totals.get("total_paise", 0),
        "meets_minimum": totals.get("meets_minimum", False),
    }
    return payload


def cart_totals(sess):
    """The server's totals, verbatim. No arithmetic happens in this process."""
    return sess.get("totals") or {
        "subtotal": 0, "tax": 0, "delivery": 0, "delivery_per_km": None,
        "total": 0, "meets_minimum": False,
    }


def refresh_cart(wa_id, sess):
    payload = nokvo_client.get_cart(RESTAURANT_SLUG, wa_id)
    _sync(sess, {"cart": payload})
    return sess["cart"]


def add_to_cart(wa_id, sess, item, spice=None, qty=1):
    """Add through the cart service.

    Keeps the old name and call shape so the presentation code below reads the
    same, but it no longer owns anything: the item id came from our own menu, so
    this is a resolved reference and goes to the structured endpoint rather than
    being turned back into a sentence for the router to re-parse.

    A failure raises. There is deliberately no local fallback, because a local
    cart is precisely the bug being removed — and it would fail silently, taking
    an order the kitchen never receives.
    """
    cart = nokvo_client.add_item(
        RESTAURANT_SLUG,
        wa_id,
        item["id"],
        qty,
        {"spice": spice} if spice else {},
    )
    return _sync(sess, {"cart": cart})


def cart_text(sess):
    cart = sess["cart"]
    if not cart:
        return "Your cart is empty."
    lines = []
    for line in cart:
        label = line["name"]
        if line["spice"]:
            label += f" ({line['spice']})"
        if line["qty"] > 1:
            label += f" x{line['qty']}"
        lines.append(f"• {label} — {rupees(line['price_paise'] * line['qty'])}")
    t = cart_totals(sess)
    lines.append("")
    lines.append(f"Subtotal: {rupees(t['subtotal'])}")
    lines.append(f"GST (5%): {rupees(t['tax'])}")
    # ⚠️ A ZERO DELIVERY LINE IS NOT FREE DELIVERY WHEN A RATE IS PRESENT — the
    # charge is per kilometre and this cart has no address yet, so the honest
    # line is the rate. Same distinction `app/chat/render.py` draws.
    if not t["delivery"] and t.get("delivery_per_km"):
        lines.append(
            f"Delivery: {rupees(t['delivery_per_km'])}/km, added with your address"
        )
    else:
        lines.append(f"Delivery: {rupees(t['delivery'])}")
    lines.append(f"*Total: {rupees(t['total'])}*")
    return "\n".join(lines)


# ---------------------------------------------------------------- intent
#
# The keyword table that used to live here is gone. It was a second classifier
# racing the IntentRouter, and the router has 1,500 benchmarked cases behind it
# while this had none. `opt_out` survives alone: it is a legal obligation that
# must work even when the backend is unreachable, so it stays local and is
# checked before anything else in `handle()`.
KEYWORDS = {
    "opt_out": r"\b(stop|unsubscribe|opt out)\b",
}

# Router intents this agent presents in its own way, grouped so the mapping is
# visible rather than scattered through `handle()`.
FAQ_INTENTS = frozenset(
    {
        "restaurant_hours",
        "restaurant_location",
        "general_restaurant_question",
        "order_status",
    }
)

RECOMMENDATION_INTENTS = frozenset(
    {
        "general_food_recommendation",
        "dish_recommendation",
        "cuisine_recommendation",
        "personalized_recommendation",
        "multi_constraint_recommendation",
        "complex_personalized_recommendation",
        "complex_multi_constraint_search",
        "multi_restaurant_discovery",
    }
)


def extract_recommendation_filters(text):
    """Pull recommendation PARAMETERS out of a message. Not classification.

    This is what remains of `classify()`. Its routing half is gone — the
    IntentRouter decides what a message means now — and what is left is the
    argument extraction the recommender needs: veg, spice, party size. The
    intent it returns is always "unknown" because nothing here decides one.
    """
    low = text.lower()
    intent = "unknown"

    veg = bool(re.search(r"\b(veg|vegetarian|no meat)\b", low)) and not re.search(
        r"\bnon.?veg\b", low
    )
    spice = next((s for s in SPICE_LEVELS if s in low), None)
    if "spicy" in low and not spice:
        spice = "hot"
    party = None
    m = re.search(r"\b(?:for\s+)?(\d+)\s*(?:people|persons|of us)\b", low)
    if m:
        party = int(m.group(1))
    elif "two people" in low or "for two" in low:
        party = 2

    return {
        "intent": intent,
        "veg_only": veg,
        "spice": spice,
        "party_size": party,
        "top_n": extract_top_n(low),
        "dish_query": text,
    }


# Spelled-out counts a diner actually uses. Beyond ten there is no point: a
# WhatsApp list holds ten rows.
_WORD_NUMBERS = {
    "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
_TOP_N = re.compile(
    r"\b(?:top|best|most\s+(?:ordered|popular))\s+(\d{1,2}|"
    + "|".join(_WORD_NUMBERS)
    + r")\b"
)

# What "what's good here?" has always shown. Unchanged, so a diner who names no
# number sees exactly what they saw before.
DEFAULT_PICKS = 3


def extract_top_n(low):
    """"top 5" -> 5. A PARAMETER, not an intent.

    "What's your top 5?" already classifies as a recommendation — the router
    has 1,500 benchmarked cases behind that — so nothing here decides what the
    message means. It reads the one number the recommender needs, which is the
    same job `extract_recommendation_filters` was left with when the keyword
    classifier was removed.

    Capped at `MAX_LIST_ROWS`, because a diner who asks for twenty and receives
    ten has been silently truncated by `send_list` with nothing to explain the
    difference.
    """
    m = _TOP_N.search(low)
    if not m:
        return DEFAULT_PICKS
    raw = m.group(1)
    n = _WORD_NUMBERS.get(raw) or int(raw)
    return max(1, min(n, MAX_LIST_ROWS))


def match_dish(text):
    """Name match against the menu. Deterministic, never model-guessed."""
    low = text.lower()
    best = None
    for _, item in all_items():
        name = item["name"].lower()
        if name in low:
            return item
        overlap = sum(1 for w in name.split() if len(w) > 3 and w in low)
        if overlap and (best is None or overlap > best[0]):
            best = (overlap, item)
    return best[1] if best else None


# ---------------------------------------------------------------- replies
def welcome():
    return [
        {
            "kind": "text",
            "body": (
                f"Welcome to *{MENU['name']}* 👋\n\n"
                f"{MENU['cuisine']} · open {MENU['hours']}\n"
                "I can show you the menu, recommend dishes, and take your order "
                "right here.\n\nWhat are you in the mood for?"
            ),
        },
    ] + menu_list()


def menu_list(page=0):
    """The category list, paged so `send_list` never has to truncate it.

    ⚠️ THE BUG THIS FIXES. `send_list` caps at ten rows ACROSS ALL SECTIONS and
    drops the excess SILENTLY — no error, no warning, and nothing on the
    diner's phone to say a category is missing. A restaurant with ten or more
    categories simply lost its last ones, and adding the "Most ordered" row
    made it one category worse.

    Truncating in the sender is invisible; paging in the builder is not. This
    never hands over more rows than fit, and when there are more it spends the
    last slot saying so.
    """
    rows = []
    # "Most ordered" leads, and only on the first page: it is the only way to
    # reach the popularity list without knowing to ask for it in words, so it
    # must never be the row that pages away.
    if page == 0:
        rows.append(
            {
                "id": "pop:top",
                "title": "🔥 Most ordered",
                "description": "What people actually pick here",
            }
        )

    categories = MENU["categories"]
    # One slot is reserved for "More" up front, and given back below when the
    # remainder turns out to fit. Sizing the page first and discovering the
    # overflow afterwards is how the off-by-one gets made.
    start = _page_start(page)
    room = MAX_LIST_ROWS - len(rows)
    remaining = categories[start:]
    shown = remaining if len(remaining) <= room else remaining[: room - 1]

    rows += [
        {
            "id": f"cat:{c['id']}",
            "title": c["title"],
            "description": f"{len(c['items'])} items",
        }
        for c in shown
    ]
    if len(shown) < len(remaining):
        rows.append(
            {
                "id": f"more:{page + 1}",
                "title": "More categories →",
                "description": f"{len(remaining) - len(shown)} more",
            }
        )

    return [
        {
            "kind": "list",
            "header": "Our Menu",
            "body": "Browse by category, or just tell me what you feel like eating.",
            "button": "View menu",
            "sections": [{"title": "Categories", "rows": rows}],
        }
    ]


def _page_start(page):
    """Where page `n` begins, walking the same arithmetic `menu_list` uses.

    Page 0 gives a slot to "Most ordered", so the pages are not equal sizes and
    the start index cannot be `page * size`. Walking it is a few lines; getting
    the closed form wrong silently skips a category, which is the failure this
    whole function exists to prevent.
    """
    index, total = 0, len(MENU["categories"])
    for n in range(page):
        room = MAX_LIST_ROWS - (1 if n == 0 else 0)
        remaining = total - index
        index += remaining if remaining <= room else room - 1
    return min(index, total)


def _row_description(item):
    """The one line WhatsApp shows under a dish name in a list."""
    parts = [rupees(item["price_paise"]), "Veg" if item["veg"] else "Non-veg"]
    tags = tag_line(item["id"])
    parts.append(tags if tags else (item.get("description") or ""))
    return " · ".join(p for p in parts if p)


def show_category(cat_id):
    cat = next((c for c in MENU["categories"] if c["id"] == cat_id), None)
    if not cat:
        return [{"kind": "text", "body": "I couldn't find that section."}]
    return [
        {
            "kind": "list",
            "header": cat["title"],
            "body": f"Here's everything in {cat['title'].lower()}. Tap to add.",
            "button": "Choose a dish",
            "sections": [
                {
                    "title": cat["title"],
                    "rows": [
                        {
                            "id": f"item:{i['id']}",
                            "title": i["name"],
                            # Tags first when the restaurant set them: "spicy ·
                            # crispy · hyderabadi" tells a diner more in a list
                            # row than the opening words of a description, and
                            # WhatsApp truncates this line hard at 72 chars.
                            "description": _row_description(i),
                        }
                        for i in cat["items"]
                    ],
                }
            ],
        }
    ]


# Breads and desserts are add-ons, never the answer to "what's good here?"
RECOMMENDABLE = ("starters", "mains")


# What the lead line is allowed to claim, given what the ranking is made of.
#
# THE WORDING IS CHOSEN BY THE DATA. This mapping is the whole mechanism: the
# agent cannot say "what people order most" unless the backend found orders to
# say it about, because the sentence is looked up by `basis` rather than
# written next to the list. Without it the old false claim would simply move.
_POPULAR_LEAD = {
    "recent": "Here's what people order most this month:",
    "all_time": "Here's what people order most:",
    "none": "Our kitchen's picks:",
}


def recommend(sess, veg_only, spice, party_size, top_n=DEFAULT_PICKS):
    # REAL ORDERS FIRST, the menu's `popular` flag as the fallback.
    #
    # `popular` is a boolean a restaurant typed into `menu.json`. It is a fine
    # thing for a kitchen to say about itself and it was never evidence of what
    # anyone ordered — which is what this list has always claimed to show.
    basis, ranked = popular_picks(MAX_LIST_ROWS)
    by_slug = {i["id"]: i for _, i in all_items()}
    pool = [by_slug[r["slug"]] for r in ranked if r["slug"] in by_slug]

    if not pool:
        basis = "none"
        pool = [i for cat, i in all_items() if cat["id"] in RECOMMENDABLE]
        pool.sort(key=lambda i: (not i["popular"], i["price_paise"]))

    # Filters apply to the RANKED pool, so "top 5 veg" is the five most ordered
    # vegetarian dishes — not the vegetarian ones that happened to survive a
    # generic top 5.
    if veg_only:
        pool = [i for i in pool if i["veg"]]
    if spice:
        exact = [i for i in pool if i["spice"] == spice]
        pool = exact or pool

    picks = pool[:top_n]
    if not picks:
        return [{"kind": "text", "body": "Nothing matched — want to see the full menu?"}]

    sess["last_shown"] = [i["id"] for i in picks]

    bits = []
    if party_size:
        bits.append(f"for {party_size}")
    if veg_only:
        bits.append("vegetarian")
    if spice:
        bits.append(spice)
    # A filtered list is "good picks", never "what people order most" — the
    # ranking is real but the diner narrowed it, so it is no longer a statement
    # about the restaurant's customers.
    lead = f"Good picks {' · '.join(bits)}:" if bits else _POPULAR_LEAD[basis]

    if party_size and party_size >= 2:
        lead += (
            f"\n\nFor {party_size}, two mains with breads is usually about right."
        )

    return [
        {"kind": "text", "body": lead},
        {
            "kind": "list",
            "header": "Most ordered" if basis != "none" else "Recommended",
            "body": "Tap any dish to add it to your order.",
            "button": "Add a dish",
            "sections": [
                {
                    "title": "Most ordered" if basis != "none" else "Our picks",
                    "rows": [
                        {
                            "id": f"item:{i['id']}",
                            "title": i["name"],
                            # Live price and tags, same as every other list here
                            # — `_row_description` reads them through
                            # `live_item`, so a console edit shows up.
                            "description": _row_description(i),
                        }
                        for i in picks
                    ],
                }
            ],
        },
    ]


def _dish_blurb(item):
    """Name, tags, description and price — what a diner sees when picking."""
    tags = tag_line(item["id"])
    lines = [f"*{item['name']}*"]
    if tags:
        lines.append(tags)
    if item.get("description"):
        lines.append(item["description"])
    lines.append(rupees(item["price_paise"]))
    return "\n".join(lines)


def offer_item(wa_id, sess, item):
    # The photo the restaurant uploaded in the console, if there is one. Menus
    # sell with pictures, and this one has been sitting in Blob Storage unused
    # because the agent rendered from `menu.json`, which has no images.
    photo = live_item(item["id"]).get("image_url")

    if "spice" in item["customizable"]:
        sess["pending"] = item["id"]
        sess["stage"] = "await_spice"
        message = {
            "kind": "buttons",
            "body": f"{_dish_blurb(item)}\n\nHow spicy would you like it?",
            "buttons": [
                {"id": f"spice:{lvl}:{item['id']}", "title": lvl.title()}
                for lvl in SPICE_LEVELS
            ],
        }
        # An image header replaces the text one, so only set a title when there
        # is no photo — otherwise the dish name appears twice.
        if photo:
            message["image"] = photo
        else:
            message["header"] = item["name"]
        return [message]

    add_to_cart(wa_id, sess, item)
    replies = added_reply(sess, item, None)
    if photo:
        # No spice step for this dish, so the photo goes out on its own, ahead
        # of the confirmation.
        return [{"kind": "image", "image": photo, "body": _dish_blurb(item)}] + replies
    return replies


def added_reply(sess, item, spice):
    label = item["name"] + (f" ({spice})" if spice else "")
    t = cart_totals(sess)
    return [
        {
            "kind": "buttons",
            "body": (
                f"Added *{label}* — {rupees(item['price_paise'])}\n\n"
                f"Cart total so far: {rupees(t['total'])}\n\n"
                "Anything else?"
            ),
            "buttons": [
                {"id": "act:more", "title": "Add more"},
                {"id": "act:cart", "title": "View cart"},
                {"id": "act:checkout", "title": "Checkout"},
            ],
        }
    ]


def checkout(sess):
    if not sess["cart"]:
        return [{"kind": "text", "body": "Your cart is empty — shall I show the menu?"}]
    t = cart_totals(sess)
    if t["subtotal"] < MENU["min_order_paise"]:
        short = MENU["min_order_paise"] - t["subtotal"]
        return [
            {
                "kind": "text",
                "body": (
                    f"Minimum order is {rupees(MENU['min_order_paise'])}. "
                    f"Add {rupees(short)} more and I'll get this placed."
                ),
            }
        ]
    sess["stage"] = "await_confirm"
    return [
        {
            "kind": "buttons",
            "header": "Order summary",
            "body": cart_text(sess),
            "footer": f"Ready in about {MENU['prep_time_minutes']} minutes",
            "buttons": [
                {"id": "confirm:yes", "title": "Place order"},
                {"id": "act:more", "title": "Add more"},
                {"id": "confirm:no", "title": "Cancel"},
            ],
        }
    ]


def order_text(order):
    """Render a placed order from what the backend actually wrote.

    Deliberately not `cart_text`: by the time this runs the cart is closed, and
    the diner should be reading the order row the kitchen will cook from, not a
    local echo of what we hoped it would be.
    """
    lines = []
    for item in order["items"]:
        label = item["name"]
        if item.get("customizations", {}).get("spice"):
            label += f" ({item['customizations']['spice']})"
        if item["quantity"] > 1:
            label += f" x{item['quantity']}"
        lines.append(f"• {label} — {rupees(item['line_total_paise'])}")
    lines += [
        "",
        f"Subtotal: {rupees(order['subtotal_paise'])}",
        f"GST (5%): {rupees(order['tax_paise'])}",
        f"Delivery: {rupees(order['delivery_paise'])}",
        f"*Total: {rupees(order['total_paise'])}*",
    ]
    return "\n".join(lines)


def place_order(wa_id, sess):
    """Place the order through OrderService.

    This used to mint an ND###### code locally and stash the order in a
    module-level `ORDERS` dict — so a confirmed order lived in one process's
    memory, vanished on restart, and never appeared in the console the
    restaurant actually watches. The order is now a Postgres row, and its
    `order.placed` event is written in the same transaction.
    """
    try:
        order = nokvo_client.place_order(RESTAURANT_SLUG, wa_id)
    except nokvo_client.CartAPIError as exc:
        # A refusal is not a failure. The backend has already written the
        # sentence — "we're closed, we open at 11am", "that dish just went off
        # the menu" — and its whole value is being specific, so it is relayed
        # verbatim. Only a genuinely unexplained error gets a generic apology.
        if exc.detail:
            return [{"kind": "text", "body": exc.detail}]
        raise

    body = (
        f"✅ Order *{order['code']}* confirmed\n\n"
        f"{order_text(order)}\n\n"
        f"{MENU['name']} is preparing your food now. "
        f"Estimated {MENU['prep_time_minutes']} minutes.\n\n"
        "I'll message you when it's on the way."
    )
    # OrderService closed the cart inside the same transaction that created the
    # order, so there is nothing to close here — only the local cache to clear.
    sess["cart"] = []
    sess["totals"] = None
    sess["stage"] = "ordered"
    return [
        {"kind": "text", "body": body},
        {"kind": "text", "body": DISCOVERY_NUDGE},
        *maybe_ask_for_taste_consent(wa_id),
    ]


DISCOVERY_NUDGE = (
    "Want to discover something new next time?\n"
    "Chat with NOKVO Dine — it learns what you like and finds you "
    "something different nearby. 🍜"
)

# ---- cross-restaurant taste sharing -----------------------------------------
#
# Asked ONCE, after a first completed order, and never again if declined. Not on
# first contact: asking a stranger for a data permission before they have
# received anything converts badly and clutters the one greeting that has to
# work. By the time food has arrived the request is legible.
#
# The wording is the agreement. If what gets shared ever widens, this text and
# `CONSENT_VERSION` in the backend both change, and every prior consent lapses.
TASTE_CONSENT_YES = "taste:yes"
TASTE_CONSENT_NO = "taste:no"

TASTE_CONSENT_ASK = (
    "One last thing — want NOKVO to remember what you enjoy, so other "
    "restaurants on NOKVO can suggest dishes you'll like?\n\n"
    "We'd only share your tastes (like \"prefers mild, vegetarian\"). Never "
    "your orders, what you spent, or where you ate."
)
TASTE_CONSENT_YES_REPLY = (
    "Done — we'll remember what you like. Send FORGET ME any time to erase it."
)
TASTE_CONSENT_NO_REPLY = (
    "No problem. Nothing about your tastes leaves this restaurant."
)
TASTE_FORGOTTEN_REPLY = (
    "Erased. Everything we'd learned about your tastes is gone, and we've "
    "stopped sharing it across restaurants."
)


def taste_consent_prompt():
    """The one-time ask, as an interactive button message."""
    return {
        "kind": "buttons",
        "body": TASTE_CONSENT_ASK,
        "buttons": [
            {"id": TASTE_CONSENT_YES, "title": "Yes, remember"},
            {"id": TASTE_CONSENT_NO, "title": "No thanks"},
        ],
    }


def maybe_ask_for_taste_consent(wa_id):
    """The prompt, or [] — asked at most once per diner, ever.

    The backend owns the "have they ordered yet, and have they already been
    asked" decision (`app/taste/consent.py:should_ask`), so the agent cannot
    drift from it and a second surface would get the same answer.

    Failure here is silent by design. A diner who just placed an order should
    see their confirmation whatever the consent service is doing.
    """
    try:
        if nokvo_client.get_consent(wa_id).get("may_ask"):
            return [taste_consent_prompt()]
    except Exception:  # noqa: BLE001
        pass
    return []


def faq_answer(text):
    low = text.lower()
    # Specific phrasings first — "how long does delivery take" is a question
    # about time, not about the delivery area.
    if any(p in low for p in ("how long", "how soon", "ready in", "prep time")):
        return MENU["faq"]["time"]
    for key, answer in MENU["faq"].items():
        if key in low:
            return answer
    if any(w in low for w in ("open", "hours", "timing")):
        return MENU["faq"]["hours"]
    if "deliver" in low:
        return MENU["faq"]["delivery"]
    if any(w in low for w in ("long", "time", "ready")):
        return MENU["faq"]["time"]
    if "pay" in low:
        return MENU["faq"]["payment"]
    return None


# ---------------------------------------------------------------- entry
def handle(wa_id, text=None, reply_id=None, message_id=None):
    """
    Returns a list of outbound message dicts.

    text       — plain text the diner typed
    reply_id   — id from an interactive list/button selection
    message_id — WhatsApp's `messages[].id`, passed through to the backend so a
                 redelivered webhook cannot apply the same cart change twice
    """
    sess = session(wa_id)

    # Opt-out is checked before anything else, always honoured, and is the
    # only path that can run while a customer is opted out.
    if text and re.search(KEYWORDS["opt_out"], text.lower()):
        OPTED_OUT.add(wa_id)
        return [
            {
                "kind": "text",
                "body": (
                    "You're unsubscribed. We won't send you any further messages "
                    "from this number.\n\nSend START at any time to opt back in."
                ),
            }
        ]

    # Erasure, checked next to opt-out because it is the same kind of promise:
    # a right the diner exercises by typing, honoured immediately, with no flow
    # to complete and no confirmation step to abandon halfway.
    #
    # Distinct from STOP. Opting out ends messaging; this ends the taste
    # profile. Someone can reasonably want one and not the other.
    if text and re.search(r"\bforget\s*me\b", text.lower()):
        try:
            nokvo_client.set_consent(wa_id, "forget")
        except Exception:  # noqa: BLE001
            return [
                {
                    "kind": "text",
                    "body": (
                        "Sorry — I couldn't reach that just now. Please send "
                        "FORGET ME again in a moment and it will go through."
                    ),
                }
            ]
        return [{"kind": "text", "body": TASTE_FORGOTTEN_REPLY}]

    if wa_id in OPTED_OUT:
        if text and re.search(r"\b(start|subscribe|resume)\b", text.lower()):
            OPTED_OUT.discard(wa_id)
            return [{"kind": "text", "body": "Welcome back! 👋"}] + welcome()
        return []

    if reply_id:
        return handle_reply(wa_id, sess, reply_id)

    if not text:
        return []

    # ONE classification, from the backend's IntentRouter. This used to be
    # `classify()` — model_router plus a keyword table — which was a second,
    # unbenchmarked classifier competing with the one that has 1,500 evaluated
    # cases behind it. The call below also applies any cart effect atomically
    # and idempotently, so routing and execution cannot disagree.
    outcome = _sync(
        sess,
        nokvo_client.handle_message(
            RESTAURANT_SLUG, wa_id, text, provider_message_id=message_id
        ),
    )
    intent = outcome["intent"]

    # A duplicate delivery already had its effect. Say nothing rather than
    # repeating a confirmation for something that happened a second ago.
    if outcome.get("duplicate"):
        return []

    # The cart or order layer handled it — it acted, or it needs an answer
    # before it can. Either way the wording is already decided; only the buttons
    # are chosen here.
    if outcome["effect"] == "NEEDS_CONFIRMATION":
        # Branch on the INTENT. This used to hardcode the cart-clear buttons,
        # which meant a cancellation confirmation offered "Yes, clear it" —
        # asking someone to approve one destructive act by describing a
        # different one. `intent` was already in the response; nothing new is
        # needed to tell them apart.
        if outcome["intent"] == "simple_cancellation_request":
            return [
                {
                    "kind": "buttons",
                    "body": outcome["reply"],
                    "buttons": [
                        {"id": "confirm:cancel_order", "title": "Yes, cancel it"},
                        {"id": "act:cart", "title": "No, keep it"},
                    ],
                }
            ]
        return [
            {
                "kind": "buttons",
                "body": outcome["reply"],
                "buttons": [
                    {"id": "confirm:clear", "title": "Yes, clear it"},
                    {"id": "act:cart", "title": "Keep my cart"},
                ],
            }
        ]

    if outcome["effect"] == "NEEDS_CLARIFICATION":
        # Several orders could be cancelled. Offer them as buttons so the diner
        # taps a code instead of typing one — an ND###### is exactly the kind of
        # string people mistype. WhatsApp allows at most three.
        codes = [c for c in outcome.get("candidates") or [] if c.startswith("ND")]
        if outcome["intent"] == "simple_cancellation_request" and 0 < len(codes) <= 3:
            return [
                {
                    "kind": "buttons",
                    "body": outcome["reply"],
                    "buttons": [
                        {"id": f"cancel:{code}", "title": code} for code in codes
                    ],
                }
            ]
        return [{"kind": "text", "body": outcome["reply"]}]

    if outcome["effect"] == "MUTATED":
        # A reorder has filled the cart, so show what is in it and offer the
        # checkout button — otherwise the diner is told "added your usual" and
        # left with nothing to do next.
        if outcome["intent"] == "reorder_request":
            refresh_cart(wa_id, sess)
            sess["stage"] = "await_confirm"
            return [
                {"kind": "text", "body": outcome["reply"]},
                {
                    "kind": "buttons",
                    "body": cart_text(sess),
                    "buttons": [
                        {"id": "confirm:yes", "title": "Place order"},
                        {"id": "act:more", "title": "Add something"},
                    ],
                },
            ]
        return [{"kind": "text", "body": outcome["reply"]}]

    if outcome["effect"] in ("REJECTED", "NOT_SUPPORTED"):
        return [{"kind": "text", "body": outcome["reply"]}]

    # A NO_MUTATION outcome that arrived with wording of its own is a DECISION,
    # not an unanswered message: "you don't have an order waiting to be
    # cancelled", "that order's already placed". `composed_by` is None for these
    # precisely because the backend refuses to let a model paraphrase a
    # decision, and without this branch they fell through to the recommendation
    # carousel — a diner asking to cancel an order they don't have was shown
    # "Here's what people order most", which answers nothing they asked.
    if outcome["effect"] == "NO_MUTATION" and outcome.get("reply") and not outcome.get(
        "composed_by"
    ):
        return [{"kind": "text", "body": outcome["reply"]}]

    # TAXONOMY GAP — checked AFTER routing, never before.
    #
    # `app.router.taxonomy` has no "show me my cart" or "check out" intent: it
    # classifies what diners ask a *restaurant*, not what drives this agent's
    # UI. So these two words are matched locally — but only once the router has
    # already declined to claim the message.
    #
    # Running this first, as it originally did, made it a second classifier
    # racing the real one, and it lost in the obvious way: "oka chicken biriyani
    # cart ki add cheyandi" contains "cart", so a Telugu ADD request was
    # answered with "Your cart is empty." The router had it right as
    # simple_cart_add; a regex overruled it before it was ever consulted.
    low = text.lower()
    if re.search(r"\b(cart|basket|bill)\b", low):
        refresh_cart(wa_id, sess)
        return [{"kind": "text", "body": cart_text(sess)}]
    if re.search(
        r"\b(checkout|check out|place order|order now|thats all|that\'s all|done)\b",
        low,
    ):
        refresh_cart(wa_id, sess)
        return checkout(sess)

    # Non-transactional intents. The backend has already composed an answer with
    # whichever model the router chose, grounded in the live menu and this
    # diner's cart — so the words come from a model and the facts come from
    # Postgres.
    #
    # What is kept is the INTERACTIVE part. A generated paragraph about the menu
    # is worse than a paragraph plus a tappable list: WhatsApp list and button
    # replies resolve to a menu item with no ambiguity at all, which is the one
    # path in this system that never needs the resolver. So the composed text
    # leads, and the affordance follows.
    parsed = extract_recommendation_filters(text)
    composed = outcome.get("composed_by") and outcome.get("reply")
    lead = [{"kind": "text", "body": outcome["reply"]}] if composed else []

    if intent == "greeting" or (sess["stage"] == "new" and intent == "unknown"):
        sess["stage"] = "browsing"
        # welcome()[0] is the canned greeting; the model's is better and in the
        # diner's own language, so it replaces it and the category list stays.
        return (lead + menu_list()) if composed else welcome()

    if intent in FAQ_INTENTS:
        if composed:
            return lead
        answer = faq_answer(text)
        if answer:
            return [{"kind": "text", "body": answer}]

    if intent == "menu_lookup":
        return lead + menu_list()

    if intent in RECOMMENDATION_INTENTS:
        suggestions = recommend(
            sess,
            parsed["veg_only"],
            parsed["spice"],
            parsed["party_size"],
            parsed["top_n"],
        )
        if composed:
            # Drop `recommend()`'s own canned lead line; keep its tappable dishes.
            return lead + [m for m in suggestions if m.get("kind") != "text"]
        return suggestions

    if composed:
        return lead

    if intent == "simple_confirmation" and sess["stage"] == "await_confirm":
        return place_order(wa_id, sess)

    # Named a dish directly — "add garlic naan"
    item = match_dish(text)
    if item:
        return offer_item(wa_id, sess, item)

    return recommend(
        sess,
        parsed["veg_only"],
        parsed["spice"],
        parsed["party_size"],
        parsed["top_n"],
    )


def handle_reply(wa_id, sess, reply_id):
    kind, _, rest = reply_id.partition(":")

    # Consent first. A tapped answer to a yes/no question must be recorded even
    # if everything else is in an odd state — and an unrecorded "No thanks"
    # would mean asking again, which is the one thing that must never happen.
    if kind == "taste":
        granting = rest == "yes"
        try:
            nokvo_client.set_consent(wa_id, "grant" if granting else "decline")
        except Exception:  # noqa: BLE001
            # Fail CLOSED: say nothing rather than confirm a permission that was
            # not stored. A diner who tapped "Yes" and sees no reply will be
            # asked again; one who is told "Done" when nothing was saved has
            # been told something false about their own data.
            return []
        return [
            {
                "kind": "text",
                "body": TASTE_CONSENT_YES_REPLY if granting else TASTE_CONSENT_NO_REPLY,
            }
        ]

    if kind == "cat":
        return show_category(rest)

    if kind == "more":
        # The next page of categories. Paging exists because `send_list` drops
        # the excess silently; see `menu_list`.
        try:
            return menu_list(int(rest))
        except ValueError:
            return menu_list()

    if kind == "pop":
        # Five, because the diner tapped a row that says "most ordered" rather
        # than asking a question with a number in it. No filters: this is the
        # unqualified list, and narrowing it is what the conversation is for.
        return recommend(sess, veg_only=False, spice=None, party_size=None, top_n=5)

    if kind == "item":
        item = find_item(rest)
        return offer_item(wa_id, sess, item) if item else [
            {"kind": "text", "body": "That dish is unavailable right now."}
        ]

    if kind == "spice":
        level, _, item_id = rest.partition(":")
        item = find_item(item_id)
        if not item:
            return [{"kind": "text", "body": "That dish is unavailable right now."}]
        add_to_cart(wa_id, sess, item, spice=level)
        sess["pending"] = None
        sess["stage"] = "browsing"
        return added_reply(sess, item, level)

    if kind == "act":
        if rest == "more":
            return menu_list()
        if rest == "cart":
            return [{"kind": "text", "body": cart_text(sess)}]
        if rest == "checkout":
            return checkout(sess)

    if kind == "cancel":
        # A tapped order code from the ambiguous case. Re-sent through the one
        # pipeline with the code attached, rather than cancelling here — the
        # backend still checks it is this diner's order, at this restaurant, and
        # still cancellable. A button is a convenience, not an authorisation.
        outcome = _sync(
            sess,
            nokvo_client.handle_message(
                RESTAURANT_SLUG, wa_id, "cancel my order",
                confirmed=True, order_code=rest,
            ),
        )
        return [{"kind": "text", "body": outcome["reply"]}]

    if kind == "confirm":
        if rest == "cancel_order":
            # Same idiom as the clear below: re-send the words with
            # confirmation so the cancellation travels the one pipeline.
            outcome = _sync(
                sess,
                nokvo_client.handle_message(
                    RESTAURANT_SLUG, wa_id, "cancel my order", confirmed=True
                ),
            )
            return [{"kind": "text", "body": outcome["reply"]}]
        if rest == "clear":
            # Re-send the same words with confirmation, so the clear travels the
            # one pipeline rather than getting a private shortcut here.
            outcome = _sync(
                sess,
                nokvo_client.handle_message(
                    RESTAURANT_SLUG, wa_id, "clear my cart", confirmed=True
                ),
            )
            return [{"kind": "text", "body": outcome["reply"]}]
        if rest == "yes":
            return place_order(wa_id, sess)
        sess["stage"] = "browsing"
        return [{"kind": "text", "body": "No problem — your cart is still here."}]

    return [{"kind": "text", "body": "Sorry, I didn't catch that."}]
