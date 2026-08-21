"""Stdlib client for the NOKVO Dine backend's diner API.

`agent.py` is dependency-free on purpose (README: the stdlib webhook survives
until App Review clears), so this uses `urllib.request` rather than `httpx`. It
is the whole reason the agent can drop its in-process cart without gaining a
SQLAlchemy dependency.

There is deliberately **no local fallback**. If the backend is unreachable the
agent raises and the diner is told something went wrong. A fallback would mean a
second cart implementation living in agent memory — which is exactly the thing
being removed, and it would fail in the worst possible way: silently taking an
order the kitchen never sees.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

API_URL = os.environ.get("NOKVO_API_URL", "http://127.0.0.1:8000").rstrip("/")
API_KEY = os.environ.get("NOKVO_DINER_KEY", "")
TIMEOUT = float(os.environ.get("NOKVO_API_TIMEOUT", "10"))


class CartAPIError(RuntimeError):
    """The backend refused or could not be reached.

    `detail` carries the server's own diner-facing sentence when there is one —
    "Spice Route Kitchen is closed right now. We open at 11am." Callers relay
    that verbatim rather than inventing an apology, because the specific reason
    is the entire value of a refusal.
    """

    def __init__(self, message: str, *, detail: str = "", status: int = 0) -> None:
        super().__init__(message)
        self.detail = detail
        self.status = status


def _request(method: str, path: str, payload=None, params=None) -> dict:
    url = f"{API_URL}{path}"
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"

    body = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=body, method=method)
    request.add_header("Content-Type", "application/json")
    request.add_header("X-Nokvo-Diner-Key", API_KEY)

    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode()[:300]
        # FastAPI puts the human sentence in `detail`. Pull it out so the
        # agent can show the diner WHY, rather than "something went wrong".
        sentence = ""
        try:
            sentence = json.loads(detail).get("detail", "") or ""
        except (ValueError, AttributeError):
            pass
        raise CartAPIError(
            f"{method} {path} -> HTTP {exc.code}: {detail}",
            detail=sentence,
            status=exc.code,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise CartAPIError(f"{method} {path} -> {exc}") from exc


def handle_message(
    restaurant_slug: str,
    diner_wa_id: str,
    message: str,
    provider_message_id: str | None = None,
    confirmed: bool = False,
    order_code: str | None = None,
) -> dict:
    """Classify and apply one diner message. Returns the outcome and the cart.

    This is the whole pipeline: routing, extraction, referent resolution,
    validation, execution. The agent contributes no routing of its own.
    """
    return _request(
        "POST",
        "/api/diner/message",
        {
            "restaurant_slug": restaurant_slug,
            "diner_wa_id": diner_wa_id,
            "message": message,
            "provider_message_id": provider_message_id,
            "confirmed": confirmed,
            # Which order the diner tapped, when they were shown several.
            "order_code": order_code,
        },
    )


def add_item(
    restaurant_slug: str,
    diner_wa_id: str,
    item_slug: str,
    quantity: int = 1,
    customizations: dict | None = None,
) -> dict:
    """Add from a resolved UI action — a button or list tap.

    `item_slug` is the id the agent already put in the button payload, taken
    from `menu.json`, which is the same string as `menu_items.slug`. No price
    crosses this boundary: the backend reads it from the menu row.
    """
    return _request(
        "POST",
        "/api/diner/cart/items",
        {
            "restaurant_slug": restaurant_slug,
            "diner_wa_id": diner_wa_id,
            "item_slug": item_slug,
            "quantity": quantity,
            "customizations": customizations or {},
        },
    )


def get_menu(restaurant_slug: str) -> dict:
    """The live menu from Postgres — including tags and uploaded photos.

    `menu.json` is only the seed. Prices, availability, descriptive tags and
    dish photos are all editable in the console, and none of that reached a
    diner while the agent rendered from the file on disk.
    """
    return _request("GET", "/api/diner/menu", params={"restaurant_slug": restaurant_slug})


def get_popular(restaurant_slug: str, limit: int = 5) -> dict:
    """The dishes this restaurant's customers actually order most.

    Ranked in Postgres from real order lines, not from the `popular` flag a
    restaurant typed into `menu.json` — which is what the agent used to sort by
    while telling diners "here's what people order most".

    Carries no order counts, deliberately: how much a restaurant sells is its
    own business and everything the agent receives is read aloud to whoever
    messaged it. What it carries instead is `basis` — "recent", "all_time" or
    "none" — so the agent can pick wording the data supports.
    """
    return _request(
        "GET",
        "/api/diner/popular",
        params={"restaurant_slug": restaurant_slug, "limit": limit},
    )


def place_order(restaurant_slug: str, diner_wa_id: str) -> dict:
    """Turn the active cart into a durable order.

    Returns the order — code, status, totals, lines — as the backend wrote it.
    The agent renders that rather than its own copy, so the confirmation a diner
    reads is the row the kitchen will see.
    """
    return _request(
        "POST",
        "/api/diner/order",
        {"restaurant_slug": restaurant_slug, "diner_wa_id": diner_wa_id},
    )


def get_cart(restaurant_slug: str, diner_wa_id: str) -> dict:
    return _request(
        "GET",
        "/api/diner/cart",
        params={"restaurant_slug": restaurant_slug, "diner_wa_id": diner_wa_id},
    )


def checkout(restaurant_slug: str, diner_wa_id: str) -> dict:
    """Close the cart and get back a snapshot of what it contained."""
    return _request(
        "POST",
        "/api/diner/cart/checkout",
        params={"restaurant_slug": restaurant_slug, "diner_wa_id": diner_wa_id},
    )


def get_consent(diner_wa_id: str) -> dict:
    """Cross-restaurant taste-sharing state for a diner.

    Not scoped to a restaurant, unlike everything else here. The decision is
    about the diner's relationship with the platform rather than with whichever
    tenant they happened to be talking to when they made it.

    `may_ask` already accounts for the "only after a first completed order"
    timing rule, so the agent does not re-implement it.
    """
    return _request("GET", "/api/diner/consent", params={"diner_wa_id": diner_wa_id})


def set_consent(diner_wa_id: str, decision: str) -> dict:
    """Record a decision: "grant", "decline" or "forget"."""
    return _request(
        "POST",
        "/api/diner/consent",
        {"diner_wa_id": diner_wa_id, "decision": decision},
    )


def configured() -> bool:
    """Whether the client has what it needs. Checked at startup, not per message."""
    return bool(API_KEY)
