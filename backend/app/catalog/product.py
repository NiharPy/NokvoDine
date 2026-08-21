"""A menu item as a Meta Commerce product.

Pure and provider-neutral, exactly like `app/channels/payloads.py` and for the
same reason: Gupshup writes into Meta's catalog, so Meta's field names, limits
and required-field rules bind whichever provider carries the write. There is no
"Gupshup product shape" to translate into — if a provider needs a different
envelope, that belongs in its adapter, not here.

⚠️ THE PRICE FIELD IS THE ONE PLACE INTEGER PAISE MEETS A DECIMAL STRING.

Meta wants `"450.75 INR"`. Everything in this codebase is integer paise and
never floats (README §5), and that invariant does not get an exception here
just because the wire format has a decimal point in it. The conversion is
`divmod`, the same way `app/core/money.py:rupees()` does it.

To be accurate rather than superstitious about it: `f"{paise / 100:.2f}"` does
produce the right string for any realistic price, so this is not a bug being
fixed. It is an invariant being kept — and the payoff is that nobody editing
this line later has to re-derive when float division is safe. Above 2**53 paise
it stops being safe, and `divmod` never was unsafe.

WHAT IS *NOT* HERE

No availability judgement beyond copying the column, and no decision about
whether an item belongs in the catalog at all. `excluded_reason()` reports why
an item cannot be a product; acting on that is the syncer's job. Keeping the
mapping total and side-effect-free is what makes it testable without a database.
"""

from __future__ import annotations

import hashlib
import json

from app.channels.payloads import clip
from app.core.config import settings
from app.models.menu import MenuItem
from app.models.restaurant import Restaurant

# Meta's documented limits for PRODUCT_ITEM.
TITLE = 100
DESCRIPTION = 5000
RETAILER_ID = 100

# Every price in this system is rupees. Named rather than inlined so the day a
# second currency appears, the compiler finds the places that assumed one.
CURRENCY = "INR"

# Meta requires `condition` on every product and validates the value. Food is
# not second-hand; this is a constant, not a column.
CONDITION = "new"

IN_STOCK = "in stock"
OUT_OF_STOCK = "out of stock"


def price_string(paise: int) -> str:
    """45075 -> "450.75 INR".

    Integer arithmetic only. See the module docstring — this is the boundary
    where the paise invariant meets a format that looks like a float, and the
    invariant wins.
    """
    whole, frac = divmod(int(paise), 100)
    return f"{whole}.{frac:02d} {CURRENCY}"


def excluded_reason(item: MenuItem) -> str | None:
    """Why this item cannot be a catalog product, or None if it can.

    Only one reason today, and it is Meta's rule rather than ours: `image_link`
    is a required field, so a dish with no photo cannot be a product at all.
    We skip it rather than substituting a placeholder — a catalog of identical
    grey plates reads as an unfinished shop, and the restaurant is told which
    dishes are missing so it can fix the actual problem.

    A skipped item is still fully orderable in chat. The catalog being partial
    is a rendering limitation, never an ordering one.
    """
    if not item.image_url:
        return "no_image"
    return None


def to_product(item: MenuItem, restaurant: Restaurant) -> dict:
    """The Meta `PRODUCT_ITEM` payload for one dish.

    Assumes `excluded_reason(item) is None`. Callers filter first; this does not
    silently emit an invalid product.
    """
    return {
        # The join key. Comes back on an inbound order as `product_retailer_id`,
        # which is the only thing tying a submitted cart line to a menu row —
        # so it must be stable across edits. `slug` is, and already carries
        # `uq_item_restaurant_slug`.
        "id": clip(item.slug, RETAILER_ID),
        "title": clip(item.name, TITLE),
        # Required by Meta, and null on plenty of real dishes. Falling back to
        # the name is honest — it repeats information rather than inventing it.
        "description": clip(item.description or item.name, DESCRIPTION),
        "price": price_string(item.price_paise),
        "availability": IN_STOCK if item.available else OUT_OF_STOCK,
        "condition": CONDITION,
        "brand": clip(restaurant.name, TITLE),
        "link": product_link(item, restaurant),
        "image_link": item.image_url,
    }


def product_link(item: MenuItem, restaurant: Restaurant) -> str:
    """Where a product points on the web.

    Meta requires `link` and rejects a product without one. It points at the
    public discovery surface (README §34) rather than the console, because this
    URL is shown to diners.
    """
    base = (settings.public_base_url or "").rstrip("/")
    return f"{base}/dine?r={restaurant.slug}&i={item.slug}"


def content_hash(product: dict) -> str:
    """A stable digest of a product's content.

    The syncer pushes an item only when this changes. That is not a nicety:
    Meta allows 100 catalog batch calls per hour, and a restaurant editing its
    menu through the console would otherwise re-push every unchanged dish on
    every pass.

    `sort_keys` because a dict's iteration order must not decide whether a
    price change is detected.
    """
    return hashlib.sha256(
        json.dumps(product, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
