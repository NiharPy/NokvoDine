"""Checkout in one form: the address is verified while the diner is looking at it.

⚠️ THIS REVERSES §44's ARCHITECTURE, AND ONLY BECAUSE ITS PREMISE EXPIRED.

`app/chat/flow.py` says it plainly: *"STATIC, NOT DATA-EXCHANGE, AND THAT IS THE
WHOLE ARCHITECTURE … an address cannot be checked against a map while the diner
is looking at it. Both of those want an endpoint, and both are worth less than
the entire encryption stack they would cost."*

That was correct arithmetic against the price at the time. The price has since
been paid for a different reason: the order tracker needed a data-exchange
endpoint, so per-tenant keys, per-tenant endpoints, provisioning, repair and
rotation-on-reconnect all exist and are verified working. The stack is no longer
a cost this feature has to justify — it is already deployed.

What it buys is the round trip §44 accepted. Today a first-time diner types
their address INTO the form, the form closes, Google's "which one is yours?"
list arrives as a separate chat message, and they tap. Three turns for one
answer. Here the candidates come back on the next screen of the same form.

⚠️ THE STATIC FLOW STAYS, AND IS THE FALLBACK. §44's flow is published and
works with no endpoint at all — which means checkout still renders when this
application is down. Making the critical surface depend on our own uptime is a
real regression, and today's tracker is the proof it is not hypothetical: it was
undecryptable for months and nobody noticed, because a tracker is secondary.
Checkout is not. So `cart_flow_id` remains, this is `cart_flow_v2_id`, and the
fallback ladder is v2 → static flow → button cart.

⚠️ AND IT IS NEVER AUTO-PUBLISHED. Meta cannot update a published flow, so a
mistake here is permanent. It is provisioned as a DRAFT, which renders for
anyone holding a role on the app — that is the rehearsal, and it is the only one
available.
"""

from __future__ import annotations

import logging

from app.core.money import rupees

log = logging.getLogger("nokvo.chat.order_flow_v2")

NAME = "NOKVO Dine order v2"
SLOT = "order_v2"

FLOW_VERSION = "7.0"
DATA_API_VERSION = "3.0"

ADDRESS = "ADDRESS"
CONFIRM = "CONFIRM"

#: Saved addresses travel in the send, same as §44. Five is the picker's cap.
MAX_SAVED = 5
#: Google rarely returns more than this and a radio of ten is unreadable.
MAX_CANDIDATES = 5

EMPTY = "-"


def _address_screen() -> dict:
    """Where it goes. Submits to the ENDPOINT rather than completing."""
    return {
        "id": ADDRESS,
        "title": "Delivery address",
        "data": {
            "heading": {"type": "string", "__example__": "Where should we send it?"},
            "total_line": {"type": "string", "__example__": "Total ₹420"},
            "saved": {
                "type": "array",
                "items": {"type": "object", "properties": {
                    "id": {"type": "string"}, "title": {"type": "string"},
                    "description": {"type": "string"},
                }},
                "__example__": [{"id": "1", "title": "Home", "description": "Flat 4"}],
            },
            "has_saved": {"type": "boolean", "__example__": True},
            "policy_url": {"type": "string", "__example__": "https://example/legal"},
        },
        "layout": {"type": "SingleColumnLayout", "children": [{
            "type": "Form",
            "name": "address_form",
            "children": [
                {"type": "TextHeading", "text": "${data.heading}"},
                {"type": "TextBody", "text": "${data.total_line}"},
                # ⚠️ `visible` BOUND TO A PLAIN BOOLEAN, never an `If` with a
                # comparison. §44 records that Meta's error catalogue demands a
                # boolean operand and gives no example of a comparison inside
                # one, and that this JSON can only be validated by uploading
                # it. An unproven construct is a deployment that fails at the
                # last step — and after publishing, permanently.
                {"type": "RadioButtonsGroup", "name": "choice",
                 "label": "Deliver to", "required": False,
                 "visible": "${data.has_saved}",
                 "data-source": "${data.saved}"},
                {"type": "TextInput", "name": "new_address",
                 "label": "Or a new address", "required": False},
                {"type": "TextInput", "name": "house",
                 "label": "Flat / house number", "required": False},
                {"type": "TextInput", "name": "landmark",
                 "label": "Landmark", "required": False},
                {"type": "EmbeddedLink", "text": "Terms and Privacy Policy",
                 "on-click-action": {"name": "open_url",
                                     "url": "${data.policy_url}"}},
                {"type": "OptIn", "name": "terms", "required": True,
                 "label": "I accept the Terms and Privacy Policy"},
                {"type": "OptIn", "name": "save", "required": False,
                 "label": "Save this address for next time"},
                # ⚠️ `data_exchange`, NOT `complete`. This is the whole feature:
                # the answer comes back onto the NEXT SCREEN instead of into the
                # chat, so the diner never leaves the form to confirm an
                # address they already typed.
                {"type": "Footer", "label": "Continue",
                 "on-click-action": {"name": "data_exchange", "payload": {
                     "step": "address",
                     "choice": "${form.choice}",
                     "new_address": "${form.new_address}",
                     "house": "${form.house}",
                     "landmark": "${form.landmark}",
                     "terms": "${form.terms}",
                     "save": "${form.save}",
                 }}},
            ],
        }]},
    }


def _confirm_screen() -> dict:
    """What Google made of it, and the payable total. Terminal."""
    return {
        "id": CONFIRM,
        "title": "Confirm",
        "terminal": True,
        "success": True,
        "data": {
            "heading": {"type": "string", "__example__": "Which one is yours?"},
            "total_line": {"type": "string", "__example__": "Total ₹420"},
            "candidates": {
                "type": "array",
                "items": {"type": "object", "properties": {
                    "id": {"type": "string"}, "title": {"type": "string"},
                    "description": {"type": "string"},
                }},
                "__example__": [{"id": "p1", "title": "Sai Residency",
                                 "description": "Road No 5"}],
            },
            "has_candidates": {"type": "boolean", "__example__": True},
            "resolved": {"type": "string", "__example__": "Flat 4, Sai Residency"},
            # ⚠️ THE BREAKDOWN EXISTS BECAUSE THE BUTTON NOW TAKES MONEY. A
            # single "Total ₹466.50" was honest while the next tap only placed
            # an order; asking somebody to PAY that without showing what the
            # delivery and the service fee are is the shape of a complaint.
            "items_line": {"type": "string", "__example__": "Items ₹400.00"},
            "delivery_line": {"type": "string", "__example__": "Delivery ₹39.00"},
            "fee_line": {"type": "string", "__example__": "NOKVO fee ₹7.50"},
            # ⚠️ THE FOOTER LABEL IS DATA-BOUND, WHICH MEANS THIS FLOW MUST BE
            # REPUBLISHED. A static "Place order" cannot name an amount, and a
            # payment button that does not say what it will charge is the one
            # thing this screen must never be.
            "pay_label": {"type": "string", "__example__": "Pay ₹466.50"},
        },
        "layout": {"type": "SingleColumnLayout", "children": [{
            "type": "Form",
            "name": "confirm_form",
            "children": [
                {"type": "TextHeading", "text": "${data.heading}"},
                {"type": "TextBody", "text": "${data.resolved}"},
                {"type": "RadioButtonsGroup", "name": "pick",
                 "label": "Confirm the address", "required": False,
                 "visible": "${data.has_candidates}",
                 "data-source": "${data.candidates}"},
                {"type": "TextBody", "text": "${data.items_line}"},
                {"type": "TextBody", "text": "${data.delivery_line}"},
                {"type": "TextBody", "text": "${data.fee_line}"},
                {"type": "TextBody", "text": "${data.total_line}"},
                # `complete` — the order is placed by the normal `nfm_reply`
                # path, which already carries every duplicate-order guard.
                # Where diner payments are on it is placed UNPAID, and the
                # payment link follows in the chat; the kitchen sees nothing
                # until Cashfree says the money arrived.
                {"type": "Footer", "label": "${data.pay_label}",
                 "on-click-action": {"name": "complete", "payload": {
                     "step": "confirm", "pick": "${form.pick}",
                 }}},
            ],
        }]},
    }


def flow_json() -> dict:
    return {
        "version": FLOW_VERSION,
        # Declaring this is what turns `data_exchange` from a validation error
        # into a call to `app/api/flows.py`.
        "data_api_version": DATA_API_VERSION,
        # Meta validates navigation against this, so a screen reachable in the
        # layout but absent here fails at UPLOAD rather than on a phone.
        "routing_model": {ADDRESS: [CONFIRM], CONFIRM: []},
        "screens": [_address_screen(), _confirm_screen()],
    }


def address_data(totals, saved, policy_url: str) -> dict:
    """What the first screen is sent with. Saved addresses travel in the send."""
    rows = [
        {"id": str(a.id), "title": (a.label or a.raw)[:30], "description": a.line[:80]}
        for a in saved[:MAX_SAVED]
    ]
    return {
        "heading": "Where should we send it?",
        "total_line": (
            f"Total {rupees(totals.total_paise)}, including tax, delivery and "
            f"the {rupees(totals.service_paise)} service fee."
        ),
        # ⚠️ NEVER AN EMPTY ARRAY WITH `has_saved` TRUE. §44 records that an
        # empty string is invalid since Flow JSON 6.0; an empty data-source
        # behind a visible component is the same class of upload failure.
        "saved": rows or [{"id": EMPTY, "title": EMPTY, "description": EMPTY}],
        "has_saved": bool(rows),
        "policy_url": policy_url,
    }


def confirm_data(
    *, heading: str, resolved: str, total_line: str, candidates,
    items_line: str = EMPTY, delivery_line: str = EMPTY,
    fee_line: str = EMPTY, pay_label: str = "Place order",
) -> dict:
    rows = [
        {"id": c.place_id, "title": c.title[:30], "description": c.subtitle[:80]}
        for c in (candidates or [])[:MAX_CANDIDATES]
    ]
    return {
        "heading": heading,
        "resolved": resolved,
        "total_line": total_line,
        "items_line": items_line,
        "delivery_line": delivery_line,
        "fee_line": fee_line,
        "pay_label": pay_label,
        "candidates": rows or [{"id": EMPTY, "title": EMPTY, "description": EMPTY}],
        "has_candidates": bool(rows),
    }


def money_lines(totals, *, paying: bool) -> dict:
    """The four strings the CONFIRM screen shows, from one set of totals.

    ⚠️ **EVERY NUMBER COMES FROM `CartTotals`, WHICH IS THE ONLY PLACE THEY ARE
    PRODUCED.** Nothing here adds anything up. If this function did its own
    arithmetic there would be two answers to "what does this cost", and the one
    on the diner's screen would be the one nobody tested.

    ⚠️ AND `EMPTY`, NOT `""`. Flow JSON 6.0 rejects an empty string, so a line
    with nothing to say says "-" — the same rule §44 records for every other
    optional string on these screens.
    """
    return {
        "items_line": f"Items {rupees(totals.subtotal_paise + totals.tax_paise)}",
        "delivery_line": (
            f"Delivery {rupees(totals.delivery_paise)}"
            if totals.delivery_paise else "Delivery included"
        ),
        "fee_line": f"NOKVO fee {rupees(totals.service_paise)}",
        "total_line": f"Total {rupees(totals.total_paise)}",
        "pay_label": (
            f"Pay {rupees(totals.total_paise)}" if paying else "Place order"
        ),
    }


# --------------------------------------------------------------- the callback


async def exchange(db, account, session, request) -> dict:
    """One call from the open form. Returns the screen to show next.

    ⚠️ IT MUTATES NOTHING. A diner is looking at a spinner while this runs, and
    the only thing it is allowed to do is answer. The cart is untouched, no
    order exists, and nothing is written except the candidate list this screen
    will need back on submission — the same rule `tracking_flow.exchange`
    follows for the same reason.

    ⚠️ NO COURIER QUOTE HERE, DELIBERATELY. §44's objection to an endpoint was
    partly that "the address is resolved after submission, where nobody is
    watching a spinner". Geocoding is one fast call and worth the wait;
    a courier quote is a second network hop against live supply and is not.
    Pricing stays where `app/chat/checkout.py` already does it.
    """
    from app.chat.address import AddressBook, AddressResolver
    from app.chat.navigation import _put_slot
    from app.cart.service import CartService

    # ⚠️ THE DINER COMES FROM THE RESOLVED SESSION, NEVER FROM THE REQUEST. A
    # decrypted callback names no diner at all — see `flow_crypto.Request` — so
    # `app/api/flows.py` looks the session up by token, scoped to this tenant,
    # and hands it here already proven to belong to this restaurant.
    diner = session.diner_wa_id
    # ⚠️ LOADED, NOT READ OFF THE ACCOUNT. `WhatsAppAccount` HAS NO
    # `restaurant` ATTRIBUTE — no column, no relationship — so this line was
    # an `AttributeError` every single time a diner submitted the address
    # screen, from the day it was written:
    #
    #   AttributeError: 'WhatsAppAccount' object has no attribute 'restaurant'
    #
    # It reached production because the only two callers that had ever run it
    # both invented the attribute first. `tests/cart/test_order_flow_v2.py`
    # did `row.restaurant = restaurant` in its fixture, and §120's
    # `diagnose flow-exchange` did `a.restaurant = restaurant` before driving
    # the exchange — then reported "ADDRESS 5 keys ok" and concluded the
    # endpoint was healthy. **A harness that repairs the object before using
    # it is testing a system that does not exist.** No test called `exchange`
    # at all, so nothing else could have caught it.
    #
    # A relationship would work too and is the wrong answer here: this is an
    # AsyncSession, a lazy load raises `MissingGreenlet`, and the point is to
    # be explicit about the one query this needs.
    from app.models.restaurant import Restaurant

    restaurant = await db.get(Restaurant, account.restaurant_id)

    carts = CartService(db)
    cart = await carts.get_cart(account.restaurant_id, diner)
    totals = await carts.calculate_totals(cart, account.restaurant_id)
    total_line = (
        f"Total {rupees(totals.total_paise)}, including tax, delivery and "
        f"the {rupees(totals.service_paise)} service fee."
    )
    # ⚠️ **STILL NO COURIER QUOTE HERE, AND THE RULE ABOVE STILL HOLDS.** A pay
    # button wants an exact number, which looks like an argument for quoting on
    # this screen — but `navigation._price_delivery` already guarantees a diner
    # is never billed above the number they last saw, and asks when a quote
    # comes back higher. So the estimate shown here is safe to pay against, and
    # the payment link minted after placement carries the settled total.
    #
    # Quoting inside the spinner would trade a real invariant for a cosmetic
    # one: a second network hop against live supply, on the screen a diner is
    # staring at, to avoid a confirmation that already exists.
    from app.orders import payments

    lines = money_lines(totals, paying=payments.enabled(restaurant))

    data = request.data or {}
    typed = str(data.get("new_address") or "").strip()
    choice = str(data.get("choice") or "").strip()
    house = str(data.get("house") or "").strip() or None
    landmark = str(data.get("landmark") or "").strip() or None
    # ⚠️ `save` FAILS OPEN, `terms` FAILS CLOSED — the split `flow.read_address`
    # already makes: fail open for a convenience, fail closed for a consent.
    save = bool(data.get("save", True))

    book = AddressBook(db)

    # ⚠️ TYPED TEXT WINS OVER THE RADIO, same as §44's `read_address`. The radio
    # keeps its pre-selected value because nothing unselected it, so treating a
    # selection as authoritative would silently ignore what they just wrote.
    if not typed and choice and choice != EMPTY:
        try:
            saved_id = int(choice)
        except ValueError:
            saved_id = 0
        address = await book.get(account.restaurant_id, diner, saved_id)
        if address is not None:
            _put_slot(session, SLOT, {
                "flow_token": request.flow_token,
                "saved_id": address.id,
                "terms": bool(data.get("terms")),
            })
            await db.commit()
            return {"screen": CONFIRM, "data": confirm_data(
                heading="Ready to order",
                resolved=address.line,
                candidates=[],
                **lines,
            )}

    if not typed:
        return {"screen": CONFIRM, "data": confirm_data(
            heading="I still need an address",
            resolved="Go back and type where it should go.",
            candidates=[],
            **lines,
        )}

    resolver = AddressResolver(db)
    candidates = []
    if resolver.configured:
        import secrets as _secrets

        token = _secrets.token_urlsafe(16)
        try:
            candidates = await resolver.suggest(
                restaurant, typed, session_token=token
            )
        except Exception:  # noqa: BLE001 — a spinner must not hang on Google
            candidates = []
    else:
        token = ""

    _put_slot(session, SLOT, {
        "flow_token": request.flow_token,
        "typed": typed,
        "house": house,
        "landmark": landmark,
        "save": save,
        "terms": bool(data.get("terms")),
        "session_token": token,
        "candidates": [c.place_id for c in candidates],
    })
    await db.commit()

    if candidates:
        heading, resolved = "Which one is yours?", typed
    elif resolver.configured:
        # ⚠️ NOT A DEAD END INSIDE A FORM. There is nowhere to "ask again" from
        # here, so the diner is told plainly and the submission falls back to
        # the chat path, which can ask.
        heading, resolved = "I couldn't find that on the map", typed
    else:
        # No key: behave exactly like "Google found nothing", per
        # `Places.configured`. The address is used as written.
        heading, resolved = "Ready to order", typed

    return {"screen": CONFIRM, "data": confirm_data(
        heading=heading, resolved=resolved, candidates=candidates, **lines,
    )}


# ------------------------------------------------------------- send and place


def enabled(restaurant_id: int) -> bool:
    from app.core.config import settings

    return settings.ordering_flow_v2_enabled and (
        not settings.ordering_pilot_restaurant_ids
        or restaurant_id in settings.ordering_pilot_restaurant_ids
    )


async def offer(db, account, restaurant, diner: str):
    """The checkout form, or None when this is not the right surface.

    ⚠️ RETURNS None RATHER THAN RAISING, exactly as `CartFlow.offer` does, and
    for the same reason: every one of these is a reason to use the SURFACE
    BELOW rather than an error. The ladder is v2 → the published static flow →
    the button cart, and each rung works without the one above it.
    """
    from app.chat.navigation import CartNavigation, _session
    from app.legal import policy_link
    from app.chat.address import AddressBook
    from app.channels import payloads
    import secrets as _secrets

    if not enabled(restaurant.id) or not getattr(account, "cart_flow_v2_id", None):
        return None

    lines, totals = await CartNavigation(db)._view(restaurant.id, diner)  # noqa: SLF001
    if not lines or not totals.meets_minimum:
        return None

    saved = await AddressBook(db).saved(restaurant.id, diner)

    # ⚠️ RECORDED ON A COLUMN, NOT ONLY IN `pending_flow`. The callback names no
    # diner, so this token is the only way back to this session — see
    # `DinerSession.flow_v2_token`.
    token = _secrets.token_urlsafe(24)
    session = await _session(db, restaurant.id, diner)
    session.flow_v2_token = token
    await db.commit()

    return payloads.flow(
        "",
        flow_id=account.cart_flow_v2_id,
        flow_token=token,
        cta="Checkout",
        body=f"{restaurant.name} — confirm your order",
        screen=ADDRESS,
        data=address_data(totals, saved, policy_link()),
        live=True,
        draft=False,
    )


async def submitted(db, restaurant, diner: str, response: dict, session) -> list[dict]:
    """The CONFIRM screen's `complete`. Places the order.

    ⚠️ THE TOKEN IS CLEARED BEFORE ANYTHING IS PLACED, which is what stops a
    redelivered submission ordering twice — the same rule `CartFlow.submitted`
    follows, and the reason its clear happens before the mutation rather than
    after.
    """
    from app.chat.address import AddressBook
    from app.chat.navigation import AddressNavigation, CartNavigation, _slot, _drop_slot
    from app.chat import render

    pending = _slot(session, SLOT)
    session.flow_v2_token = None
    _drop_slot(session, SLOT)
    await db.commit()

    if not pending:
        # Replayed, or from a form we no longer remember sending.
        log.warning("checkout v2 submission with no pending state")
        return await CartNavigation(db).summary(restaurant.id, diner)

    if not pending.get("terms"):
        # `terms` is `required` in the JSON, so this is a client that did not
        # honour it. Refused rather than assumed — a consent fails closed.
        return [render.address_not_understood()]

    nav = AddressNavigation(db)

    if pending.get("saved_id"):
        address = await AddressBook(db).get(
            restaurant.id, diner, int(pending["saved_id"])
        )
        if address is not None:
            return await nav.use_saved(restaurant, diner, address)

    picked = str(response.get("pick") or "").strip()
    typed = str(pending.get("typed") or "")

    # ⚠️ THE PICK MUST BE ONE WE OFFERED. It arrives from the diner's client,
    # so an id we never sent is a claim, not a choice — and `adopt` would spend
    # a Google Details call on it. The same rule the chat list follows by
    # indexing into `candidates` rather than trusting a payload.
    if picked and picked != EMPTY and picked in (pending.get("candidates") or []):
        address = await nav._resolver.adopt(  # noqa: SLF001
            restaurant.id, diner, picked,
            typed=typed,
            session_token=pending.get("session_token") or "",
            house_number=pending.get("house"),
            landmark=pending.get("landmark"),
            persist=bool(pending.get("save", True)),
        )
        if address is not None:
            return await nav._review_or_place(restaurant, diner, address)  # noqa: SLF001
        return [render.address_not_verified()]

    if not pending.get("candidates") and typed and not nav._resolver.configured:  # noqa: SLF001
        # No Places key: the address is used as written, exactly as
        # `Places.configured` requires — "behave EXACTLY like one where Google
        # found nothing … rather than like one that is broken".
        from app.chat.address import AddressBook as _Book

        address = await _Book(db).remember(
            restaurant.id, diner, typed,
            house_number=pending.get("house"),
            landmark=pending.get("landmark"),
            persist=bool(pending.get("save", True)),
        )
        return await nav._review_or_place(restaurant, diner, address)  # noqa: SLF001

    # No usable pick: fall back to the chat path, which can ask again. Nothing
    # has been ordered and the cart is intact.
    return await nav.from_text(
        restaurant, diner, typed,
        house=pending.get("house"),
        landmark=pending.get("landmark"),
        save=bool(pending.get("save", True)),
    ) if typed else await CartNavigation(db)._checkout(restaurant, diner)  # noqa: SLF001
