"""The menu as a WhatsApp catalog.

Two halves that look unrelated and are not:

  * **Out** — `menu_items` are pushed into the restaurant's Meta Commerce
    catalog, so a diner can browse the whole menu with photos and prices
    instead of ten truncated list rows.

  * **In** — a diner fills the catalog's own cart and submits it, which arrives
    as an inbound `order` message: a cart the CUSTOMER assembled, carrying the
    CATALOG's prices.

The second is why this package is more than a renderer. An `order` payload
states its own prices and its own catalog id, and neither can be trusted: the
prices are re-derived from `menu_items` and the catalog id is checked against
the restaurant's own. A submitted cart becomes a `CartService` cart and goes
through `OrderService.place_order` like any other, so admission control, the
minimum-order check and deterministic pricing all still apply.

The catalog SUPPLEMENTS the interactive-list flow and never replaces it. It
depends on a connected catalog, commerce settings being on, and products having
passed Meta's automatic review — three things that can independently be false.
When any is, the bot falls back to lists. Losing the catalog costs a nicer
rendering, never the ability to order.
"""
