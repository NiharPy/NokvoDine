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
from datetime import UTC, datetime

from app.core.money import includes_phrase, rupees
from app.models.order import FulfilmentMode

log = logging.getLogger("nokvo.chat.order_flow_v2")

#: ⚠️ **THE NAME IS THE VERSION, AND BUMPING IT IS HOW A PUBLISHED FLOW
#: GETS REPLACED.** Meta cannot update a published flow, so changed JSON
#: needs a NEW OBJECT — and `_provision_order_flow_v2/v3` decide they
#: need one by noticing the stored id points at a flow carrying the
#: PREVIOUS name. Editing the JSON without bumping this ships a change
#: that can never reach a diner.
#:
#: Bumped for: consent ticks (§143).
#:
#: ⚠️ **BUMPED TO MINT A REPLACEMENT FOR A DRIFTED PUBLISHED OBJECT (§230).**
#: `diagnose flow-published` measured restaurant 15's live object against this
#: definition and reported "THE PUBLISHED JSON IS NOT WHAT THIS CODE BUILDS".
#: A published flow cannot be corrected in place — the edit that would fix it
#: returns it to DRAFT (§224) — so §225 refuses to adopt a drifted one and
#: leaves the column null, which costs the tenant this rung of the ladder. The
#: name IS the version: bumping it is how a replacement gets minted, and §229
#: publishes that replacement on its own.
NAME = "NOKVO Dine order v2.2"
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
            #: ⚠️ THE PROMOS LABEL NAMES THE RESTAURANT, because "we" is not a
            #: party a diner can consent to. The label IS the agreement — see
            #: `marketing/consent.py` — so widening what is sent means bumping
            #: `MARKETING_CONSENT_VERSION`, not editing the string quietly.
            "restaurant_name": {"type": "string", "__example__": "Nihar's Biriyani"},
            #: What they answered last time, so the box reflects their current
            #: state rather than silently revoking it.
            "taste_default": {"type": "boolean", "__example__": False},
        },
        "layout": {"type": "SingleColumnLayout", "children": [{
            "type": "Form",
            "name": "address_form",
            # ⚠️ **SEEDING LIVES ON THE FORM, NOT ON THE COMPONENT.** An
            # `init-value` on the OptIn itself is what the API refuses:
            #
            #   INVALID_PROPERTY_KEY — Property 'init-value' is not allowed in
            #   'OptIn' component.
            #
            # Measured, from a real provisioning attempt — `app/chat/flow.py`
            # had it right all along and this was written from memory instead of
            # from the file next door. §53's lesson, again: Flow JSON can only be
            # validated by handing it to Meta.
            #
            # ⚠️ `promos` IS ABSENT ON PURPOSE, and `terms` for the mirror
            # reason. Seeding exists so a CONTINUOUS permission is not silently
            # revoked by somebody who did not notice the box; marketing consent
            # is an affirmative action each time, so a pre-ticked box would be
            # the opposite of the thing it records. `terms` is `required`, so
            # every order is a fresh acceptance.
            "init-values": {"taste": "${data.taste_default}"},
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
                # ⚠️ **THESE TWO WERE MISSING FROM THIS FLOW ENTIRELY**, and
                # this is the form diners actually reach — the static flow in
                # `app/chat/flow.py` has carried them since §26 while v2 and v3
                # shipped with neither. `ConsentSource.checkout` therefore named
                # a source nothing could produce.
                #
                # ⚠️ SEPARATE TICKS, NOT FOLDED INTO `terms`. Sharing tastes
                # across restaurants is a different permission from agreeing to
                # the terms of this order, and being MARKETED TO by a business
                # is a third. DPDP requires consent specific and unbundled; Meta
                # requires an opt-in that is demonstrable and names what will
                # arrive. One box meaning three things satisfies neither.
                #
                # ⚠️ **`taste` AND `save` ARE REQUIRED; `promos` IS NOT, AND THE
                # LINE BETWEEN THEM IS THE WHOLE POINT.** All three used to be
                # optional on one argument — "consent conditioned on getting
                # dinner is not freely given" — which is sound for MARKETING and
                # is why `promos` still carries no `required`. Forcing that one
                # is the pattern DPDP s6 forbids, and a coerced opt-in is not an
                # opt-in at Meta either: forced ticks produce block reports,
                # block rate is what Meta acts on, and marketing complaints land
                # on the WhatsApp integration this whole product runs on.
                #
                # The other two are not marketing. `save` retains an address for
                # the diner's own next order, and `taste` is what makes the
                # platform's suggestions work at all — both are terms of using
                # the product rather than permission to contact somebody, and
                # both sit under the Privacy Policy the tick above accepts.
                # Requiring them was a deliberate product decision (2026-09-27).
                #
                # ⚠️ IF THIS EVER GROWS TO COVER `promos`, IT IS NOT A TWEAK. It
                # is the one change on this screen that puts App Review at risk.
                {"type": "OptIn", "name": "taste", "required": True,
                 "label": (
                     "Remember what I like, so other NOKVO restaurants can "
                     "suggest dishes for me"
                 )},
                {"type": "OptIn", "name": "promos",
                 # ⚠️ NOT SEEDED FROM A PREVIOUS ANSWER, AND NOT REQUIRED. A
                 # pre-ticked marketing box is a setting somebody has to notice
                 # to escape; an affirmative action each time is what makes it
                 # consent — and the same sentence is why this is the one box a
                 # diner may leave alone and still eat.
                 "label": "Send me offers and new dishes from ${data.restaurant_name}"},
                {"type": "OptIn", "name": "save", "required": True,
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
                     "taste": "${form.taste}",
                     "promos": "${form.promos}",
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
            # delivery and the platform fee are is the shape of a complaint.
            "items_line": {"type": "string", "__example__": "Items ₹400.00"},
            "delivery_line": {"type": "string", "__example__": "Delivery ₹39.00"},
            "fee_line": {"type": "string", "__example__": "Platform fee ₹7.50"},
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


def address_data(
    totals,
    saved,
    policy_url: str,
    *,
    restaurant_name: str = "",
    taste_consented: bool = False,
) -> dict:
    """What the first screen is sent with. Saved addresses travel in the send.

    ⚠️ `restaurant_name` IS PART OF A CONSENT LABEL, not decoration: "offers
    from us" is not something a diner can agree to, because "us" is not a party.
    """
    rows = [
        {"id": str(a.id), "title": (a.label or a.raw)[:30], "description": a.line[:80]}
        for a in saved[:MAX_SAVED]
    ]
    return {
        "heading": "Where should we send it?",
        # ⚠️ "INCLUDING … DELIVERY" IS A LIE ON A PER-KM KITCHEN (README §146),
        # AND THIS IS THE WORST SCREEN TO TELL IT ON: the diner is one tap from
        # an address, and the number they were told was final is about to grow
        # by the delivery this sentence claimed was in it. So the same total is
        # described two ways, from `unpriced_delivery`.
        # ⚠️ WORDED FROM `includes_phrase`, WHICH DROPS THE FEE WHEN THE KITCHEN
        # IS PAYING IT. Hard-coding it here was safe only while every order
        # carried one; a diner whose restaurant covers the fee must not be told
        # their total includes a charge they were never billed.
        "total_line": (
            f"Items and {includes_phrase(totals.service_paise, delivery=False)} "
            f"come to "
            f"{rupees(totals.total_paise)}. Delivery is "
            f"{rupees(totals.delivery_per_km_paise)}/km and is added once you "
            "choose an address."
            if totals.unpriced_delivery
            else (
                f"Total {rupees(totals.total_paise)}, including "
                f"{includes_phrase(totals.service_paise, delivery=True)}."
            )
        ),
        # ⚠️ NEVER AN EMPTY ARRAY WITH `has_saved` TRUE. §44 records that an
        # empty string is invalid since Flow JSON 6.0; an empty data-source
        # behind a visible component is the same class of upload failure.
        "saved": rows or [{"id": EMPTY, "title": EMPTY, "description": EMPTY}],
        "has_saved": bool(rows),
        "policy_url": policy_url,
        "restaurant_name": restaurant_name,
        # Reflects their current state so the box does not silently revoke a
        # permission they already gave. `promos` is deliberately NOT seeded.
        "taste_default": taste_consented,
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


def money_lines(totals, *, paying: bool, exact: bool = True) -> dict:
    """The four strings the CONFIRM screen shows, from one set of totals.

    ⚠️ **EVERY NUMBER COMES FROM `CartTotals`, WHICH IS THE ONLY PLACE THEY ARE
    PRODUCED.** Nothing here adds anything up. If this function did its own
    arithmetic there would be two answers to "what does this cost", and the one
    on the diner's screen would be the one nobody tested.

    ⚠️ AND `EMPTY`, NOT `""`. Flow JSON 6.0 rejects an empty string, so a line
    with nothing to say says "-" — the same rule §44 records for every other
    optional string on these screens.

    ⚠️ **`exact` IS WHETHER A COURIER CAN STILL MOVE THIS NUMBER, AND IT IS THE
    ONLY THING THAT LETS THE BUTTON NAME AN AMOUNT.** "Pay ₹466.50" is a
    promise, and making it against a flat fee that `place` is about to re-quote
    is how the bill a diner accepted stopped being the bill they were sent.
    Where the fee is still an estimate the footer says "Place order", both
    money lines say so, and the payment link that follows names the settled
    total — which is a number they read before paying rather than after.
    """
    # ⚠️ AN UNPRICED DELIVERY IS NEVER EXACT, WHATEVER THE CALLER SAID. A
    # per-kilometre fee with no address behind it (README §146) is a number
    # nobody has worked out yet, so the belt-and-braces `and` here is what
    # stops a "Pay ₹466.50" button promising a total that is missing its
    # delivery line. `settled()` decides the same thing one layer up; this is
    # the guard that does not depend on every caller having asked it.
    exact = exact and not totals.unpriced_delivery
    estimated = "" if exact else " (estimated)"
    return {
        # ⚠️ ADDING THE TAX HERE IS RIGHT ONLY WHEN IT WAS ADDED TO THE
        # PRICE. On an inclusive menu `subtotal_paise` already contains it,
        # so this sum would overstate the food by the tax and disagree with
        # the total on the same screen.
        "items_line": (
            f"Items {rupees(totals.subtotal_paise)}"
            if totals.tax_included
            else f"Items {rupees(totals.subtotal_paise + totals.tax_paise)}"
        ),
        # ⚠️ FOUR CASES NOW, AND EVERY ONE OF THEM IS A ₹0 LINE EXCEPT THE
        # FIRST. "Delivery included" is a promise of free delivery; a kitchen
        # that charges by the kilometre has made no such promise, it simply has
        # no address yet — so it states the rate. Reading `delivery_paise`
        # alone would turn every pre-address screen into an offer of free
        # delivery followed by a charge.
        #
        # ⚠️ TAKEAWAY IS ASKED FIRST, BECAUSE IT IS THE ONE CASE THE MONEY
        # CANNOT REVEAL. The other three are distinguishable from the figures;
        # a collection and a free delivery carry identical numbers, and only
        # `totals.takeaway` separates them. Getting this order wrong tells
        # somebody standing in a queue that their food is on its way.
        "delivery_line": (
            "Eating in — we'll bring it to your table"
            if totals.mode is FulfilmentMode.dine_in
            else "Collect from the restaurant"
            if totals.takeaway
            else (
                f"Delivery {rupees(totals.delivery_paise)}{estimated}"
                if totals.delivery_paise
                else (
                    f"Delivery {rupees(totals.delivery_per_km_paise)}/km"
                    if totals.unpriced_delivery
                    else "Delivery included"
                )
            )
        ),
        # ⚠️ **`EMPTY`, NOT "Platform fee ₹0", AND NOT A STRUCTURAL CHANGE.** A
        # Flow's layout is fixed and published, and republishing one is the
        # single irreversible act in this repository — see
        # `.github/workflows/publish-flows.yml`. So the fee is removed from
        # this screen by what travels in the SEND, never by hiding a component:
        # `confirm_data` has defaulted this slot to `EMPTY` since it was
        # written, which means "-" in this slot is a state the PUBLISHED flow
        # already renders. No republish, and no layout nobody has seen.
        "fee_line": (
            EMPTY
            if not totals.service_paise
            else f"Platform fee {rupees(totals.service_paise)}"
        ),
        "total_line": f"Total {rupees(totals.total_paise)}{estimated}",
        "pay_label": (
            f"Pay {rupees(totals.total_paise)}"
            if paying and exact else "Place order"
        ),
    }


def quotable(restaurant) -> bool:
    """Is there a courier in this restaurant's pricing path at all?

    The same two guards `navigation._price_delivery` opens with, asked before
    the screen is built rather than after it is answered: the restaurant's own
    rider means there is no courier to ask, and a flat fee means the restaurant
    absorbs whatever a courier says. In both, `delivery_fee_paise` IS the final
    number and CONFIRM can name it without qualifying it.

    THE CONFIGURATION HALF OF THE QUESTION ONLY. `settled` is the whole of it —
    a restaurant that is quotable on paper still has nothing to ask when no
    courier account is usable.
    """
    return not restaurant.self_delivery and not restaurant.flat_delivery_fee


def prices_by_distance(restaurant) -> bool:
    """Does this kitchen's delivery fee need an address before it is a number?

    README §146: a self-delivering restaurant charges a RATE PER KILOMETRE, so
    `rate × distance` is knowable only once there is a door to measure to. A
    rate of NULL or 0 is not this — those are "never configured" and "free",
    both of which are final without an address.

    The mirror of `quotable` for the path that has no courier in it, and the
    reason both exist: a screen must know whether the number it is about to
    print can still move.
    """
    return bool(
        getattr(restaurant, "self_delivery", False)
        and getattr(restaurant, "self_delivery_per_km_paise", None)
    )


async def settled(db, restaurant, *, totals=None) -> bool:
    """Is the delivery fee ALREADY the final number, with no address?

    Two ways to be certain: a flat fee the restaurant absorbs the difference on,
    or no usable courier account at all — where `quote_at_checkout` returns
    `None` after one indexed query and `place` therefore bills the flat fee too.

    ⚠️ **"THE RESTAURANT'S OWN RIDER" USED TO BE THE FIRST OF THREE AND IS NOW
    THE ONE CERTAIN "NO".** README §146 made that fee a rate per kilometre, so
    a kitchen carrying its own food is precisely the kitchen whose price cannot
    be known until an address is — and since README §145 that is every kitchen
    on the platform. The common case therefore flipped: most screens here now
    say "(estimated)" until the address screen is answered, and the one below
    it names the settled total.

    ⚠️ **THE SECOND IS NOT AN OPTIMISATION, IT IS WHY A FLAT-FEE KITCHEN STILL
    GETS AN EXACT SCREEN.** No restaurant has a working courier today. Without
    it, a restaurant on a flat fee would mark an exact price "(estimated)" and
    refuse to name it on the button — a promise withdrawn because of a
    dependency nobody has connected, which is the failure `app/chat/places.py`
    refuses to cause from the other direction: *"a missing dependency becoming
    a restaurant that cannot take orders"*.

    ⚠️ AND IT ASKS `couriers_for`, NOT THE ACCOUNT TABLE. A disabled account, an
    open circuit and an undecryptable credential all mean the same thing here —
    nothing will answer a quote — and the registry is where that judgement is
    already made. Asking it twice, differently, is how the screen and `place`
    would come to disagree.
    """
    # ⚠️ **TAKEAWAY IS THE ONE CASE THAT IS CERTAIN BY CONSTRUCTION, AND IT IS
    # ASKED FIRST BECAUSE IT OUTRANKS THE KITCHEN'S OWN RATE.** There is no
    # delivery fee and no address is coming, so nothing can move the total —
    # `prices_by_distance` directly below would otherwise answer False for
    # every kitchen on the platform and mark an exact number "(estimated)".
    #
    # ⚠️ AND IT TAKES `totals` RATHER THAN READING THE RESTAURANT, because
    # takeaway is a property of THIS ORDER, not of the kitchen: the same
    # restaurant answers both ways within a minute. `totals` is `None` for
    # callers that have no cart in hand, and those are asking about the
    # restaurant, which is the question the rest of this function answers.
    if totals is not None and totals.takeaway:
        return True

    # ⚠️ ASKED BEFORE `quotable`, BECAUSE THE OWN-RIDER ANSWER FLIPPED. "Their
    # own rider" used to be the strongest reason a fee was final — one flat
    # number, no third party. Since README §146 it is the one case that is
    # NEVER final without an address, and leaving this below the `quotable`
    # check would have every per-km kitchen answer "settled" on the courier
    # branch's reasoning.
    if prices_by_distance(restaurant):
        return False
    if not quotable(restaurant):
        return True
    from app.delivery import registry

    return not await registry.couriers_for(db, restaurant.id)


async def _priced_for(db, restaurant, diner: str, address, totals):
    """The bill for THIS address, courier already asked. `(totals, fee)`.

    ⚠️ **THIS IS THE QUOTE THAT USED TO HAPPEN AFTER THE FORM CLOSED**, and
    moving it here is the whole point: `navigation.place` was the only place a
    delivery was ever priced, so the diner accepted one number in the form and
    `place` minted a payment link for another.

    A `None` fee means nothing was quoted — no courier, no coverage, or the
    2-second deadline — and it is NOT pinned. `place` will ask again, which may
    yet succeed, and its `confirm_higher_delivery` still guards the direction
    that costs somebody money. The screen says "estimated" rather than
    pretending the flat fee was a quote.
    """
    from app.cart.service import CartService
    from app.delivery.pricing import quote_at_checkout

    if prices_by_distance(restaurant):
        # ⚠️ THE KITCHEN'S OWN RATE, MEASURED TO THIS ADDRESS (README §146).
        # No call goes out and nothing can time out — it is `rate × distance` —
        # so the fee comes back non-None and the screen names a real total on
        # its button instead of the "(estimated)" a courier path has to use.
        carts = CartService(db)
        cart = await carts.get_cart(restaurant.id, diner)
        priced = await carts.calculate_totals(cart, restaurant.id, address=address)
        return priced, priced.delivery_paise

    if not quotable(restaurant):
        return totals, None

    quote = await quote_at_checkout(
        db, restaurant, diner, address, order_value_paise=totals.total_paise
    )
    if quote is None:
        return totals, None

    # ⚠️ RECOMPUTED, NOT ARITHMETIC AT THE RENDER LAYER — `calculate_totals` is
    # "the only place these numbers are produced", the same rule
    # `_price_delivery` follows when it reprices for the confirmation.
    carts = CartService(db)
    cart = await carts.get_cart(restaurant.id, diner)
    priced = await carts.calculate_totals(
        cart, restaurant.id, delivery_paise_override=quote.fee_paise
    )
    return priced, int(quote.fee_paise)


def _pin(fee_paise: int | None) -> dict:
    """The slot fields that carry a quote from the screen to the placement.

    ⚠️ IT EXPIRES, AND `navigation._QUOTE_HOLD` IS THE ONE DEFINITION OF HOW
    LONG. A quote is a third party's number with a TTL; honouring a stale one
    because it happens to be written down is how a diner gets billed last
    hour's price for this hour's journey.
    """
    if fee_paise is None:
        return {}
    from app.chat.navigation import _QUOTE_HOLD

    return {
        "fee_paise": int(fee_paise),
        "fee_expires_at": (datetime.now(UTC) + _QUOTE_HOLD).isoformat(),
    }


def _pinned_fee(pending: dict) -> int | None:
    """The fee CONFIRM named, if it is still honourable. `None` re-quotes.

    Unreadable or expired is `None` rather than a raise: the fallback is the
    behaviour that shipped for months, and a malformed slot must not be the
    thing that stops an order.
    """
    fee = (pending or {}).get("fee_paise")
    if fee is None:
        return None
    try:
        until = datetime.fromisoformat(str(pending.get("fee_expires_at") or ""))
        fee = int(fee)
    except (TypeError, ValueError):
        log.warning("unreadable pinned delivery fee on a v2 submission")
        return None
    if until <= datetime.now(UTC):
        log.info("pinned delivery quote expired before the form was submitted")
        return None
    return fee


# --------------------------------------------------------------- the callback


async def _taste_consented(db, diner: str) -> bool:
    """What they answered last time. False on any failure — a checkout must not
    fail because a consent row could not be read."""
    from app.taste.consent import status as consent_status

    try:
        return bool((await consent_status(db, diner))["shares"])
    except Exception:  # noqa: BLE001
        log.exception("could not read taste consent for %s", diner)
        return False


async def exchange(db, account, session, request) -> dict:
    """One call from the open form. Returns the screen to show next.

    ⚠️ IT MUTATES NOTHING. A diner is looking at a spinner while this runs, and
    the only thing it is allowed to do is answer. The cart is untouched, no
    order exists, and nothing is written except the candidate list this screen
    will need back on submission — the same rule `tracking_flow.exchange`
    follows for the same reason.

    ⚠️ A COURIER IS QUOTED HERE WHEN — AND ONLY WHEN — THE ADDRESS IS ALREADY
    FINAL, which is the saved-address branch. This reverses the rule that stood
    while the flow only placed an order: quoting was "a second network hop
    against live supply" bought to avoid a confirmation that already existed.
    The confirmation stopped existing. `_review_or_place` skips
    `checkout.review` wherever diner payments are on, so CONFIRM's footer is
    now the last number read before a payment link is minted, and an estimate
    on it is a promise this application cannot keep. The hop is deadlined at
    two seconds (`dispatch.QUOTE_DEADLINE_SECONDS`) and fails soft.

    A TYPED address is NOT final here — Google's candidates are chosen on the
    next screen — so it keeps the flat estimate, says so, and is priced by
    `place` exactly as before.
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
    from app.orders import payments

    paying = payments.enabled(restaurant)
    # Whether the flat fee is already the answer — own rider, flat fee, or no
    # courier that could be asked. Read once: it is a query, and every branch
    # below needs it.
    certain = await settled(db, restaurant, totals=totals)
    # What every branch that does NOT know the final address falls back to: the
    # flat fee, marked as an estimate only where a courier could still move it.
    lines = money_lines(totals, paying=paying, exact=certain)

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
            # ⚠️ THE ONE BRANCH WHERE THE ADDRESS IS ALREADY FINAL, so it is the
            # one branch that can name a price somebody can be held to. The
            # quote is PINNED into the slot and `submitted` hands it back to
            # `place` as `delivery_paise_override`, which suppresses the second
            # quote — "asking a courier a second time would produce a second
            # number and bill something other than what was just agreed to".
            priced, fee = await _priced_for(
                db, restaurant, diner, address, totals
            )
            _put_slot(session, SLOT, {
                "flow_token": request.flow_token,
                "saved_id": address.id,
                "terms": bool(data.get("terms")),
                "taste": bool(data.get("taste")),
                "promos": bool(data.get("promos")),
                **_pin(fee),
            })
            await db.commit()
            return {"screen": CONFIRM, "data": confirm_data(
                heading="Ready to order",
                resolved=address.line,
                candidates=[],
                **money_lines(
                    priced,
                    paying=paying,
                    # A quote that did not come back leaves the flat fee, which
                    # `place` may still replace when a courier answers it and
                    # not this one — so unless the fee was settled anyway, it
                    # is an estimate and the screen says so.
                    exact=fee is not None or certain,
                ),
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
        # ⚠️ MISSING MEANS NO, for both. An old published flow object sends
        # neither field, and `flow.py` already settled that reading: a missing
        # tick is not a tick. Failing open here would consent every diner still
        # holding a message from the previous flow.
        "taste": bool(data.get("taste")),
        "promos": bool(data.get("promos")),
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

    # §227: no tenant cohort. The ladder below this rung is what handles a
    # tenant that cannot use it — a null id falls through to the static flow.
    return settings.ordering_flow_v2_enabled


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

    # §228: a DRAFT renders for nobody and the static flow below works. Folded
    # into the same condition the other two refusals use, because every one of
    # them means "use the surface below".
    # §231 joins §228 here: a flow nothing can decrypt is as unusable as a
    # draft, and the static flow below needs no key at all.
    from app.chat.flow_publish import known_draft, no_flow_key

    if (
        not enabled(restaurant.id)
        or not getattr(account, "cart_flow_v2_id", None)
        or known_draft(account, "cart_flow_v2_id")
        or no_flow_key(account)
    ):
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
        data=address_data(
            totals,
            saved,
            policy_link(),
            restaurant_name=restaurant.name,
            taste_consented=await _taste_consented(db, diner),
        ),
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

    # ⚠️ RECORDED BEFORE THE ORDER IS PLACED, AND ON EVERY CHECKOUT. The diner
    # just ticked or did not tick these on the screen they submitted, so this IS
    # their current answer — and an order that then fails on an address problem
    # must not also lose the permission they just gave. Unticking is how either
    # is withdrawn; see `record_checkout_consent`.
    from app.chat.navigation import record_checkout_consent

    await record_checkout_consent(
        db,
        restaurant,
        diner,
        taste=bool(pending.get("taste")),
        promos=bool(pending.get("promos")),
    )

    nav = AddressNavigation(db)

    # ⚠️ **BEFORE EVERY ADDRESS BRANCH, BECAUSE NONE OF THEM CAN ANSWER THIS.**
    # A collection has no saved id, no pick and nothing typed, so it would fall
    # through all four and land on `_checkout` — which asks "where should we
    # deliver this?" and would loop a diner standing at the counter back into
    # the one question their order has no answer to.
    #
    # `place(address=None)` has been addressless-safe since it was written:
    # every address-dependent step inside it is guarded, because two of the
    # three placement paths never had one.
    if pending.get("takeaway"):
        return await nav._cart.place(restaurant, diner, None)  # noqa: SLF001

    if pending.get("saved_id"):
        address = await AddressBook(db).get(
            restaurant.id, diner, int(pending["saved_id"])
        )
        if address is not None:
            # The fee CONFIRM named, carried through so the bill equals the
            # button. `None` — nothing quoted, or the quote went stale while
            # the form sat open — re-quotes in `place` exactly as before.
            return await nav.use_saved(
                restaurant, diner, address,
                delivery_paise_override=_pinned_fee(pending),
            )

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
