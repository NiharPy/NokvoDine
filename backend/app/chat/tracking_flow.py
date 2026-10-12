"""The diner's order tracker, as a WhatsApp Flow.

TWO SCREENS. `TRACK` is the order as it stood when the message was sent, plus a
link out to a live page. `REVIEW` is a rating and a comment.

⚠️ DATA-EXCHANGE, AND THE ONLY FLOW HERE THAT IS. §44 declined this stack for
the cart and the customize flow and that judgement stands: their data is fresh
the moment the message leaves, so an endpoint would buy nothing and cost a
keypair, a rotation procedure and a health check to own.

An order is the case where it does not stand. It moves for forty minutes after
the tracker is sent, and a baked screen shows what was true when the kitchen
accepted — which is why there used to be four separate messages (cooking,
ready, on its way, delivered) carrying the state this surface could not. Those
are gone. One live surface replaced them, and `app/chat/flow_crypto.py` is what
that cost.

⚠️ THE PRICE IS THAT THE ENDPOINT HAS TO BE UP. A static flow renders from the
message itself and cannot fail; this one asks us on every open. That is a real
regression in failure modes, taken deliberately, and it is why `ping` is
answered honestly — a deployment that cannot decrypt refuses the health check
rather than claiming to be live.

⚠️ THE MAP IS STILL A LINK, AND FOR AN UNCHANGED REASON. Flow JSON has no map
component, live data or not, so "where is my rider" is answered at `/t/<token>`
where a map can actually be drawn. What became live is the STATUS — the
sentence that used to arrive as four messages.

⚠️ THE `flow_token` IS THE ORDER'S TRACKING TOKEN, AND THAT IS DELIBERATE.
`app/api/webhooks.py` tells two flows apart by a `kind` stored on the diner's
session — a single slot, overwritten by the next cart. This flow outlives many
carts: it is sent when the kitchen accepts and may be answered an hour later,
long after `pending_flow` has moved on. Reusing the tracking token means the
submission identifies its own order by the same hash lookup the tracking page
uses, with no session state involved and nothing to be overwritten.

⚠️ NO `If`, AND NO REPEATER. Both constraints are `app/chat/flow.py`'s, learned
against Meta's validator: a condition's operand must be a boolean, and a layout
cannot repeat a component group over an array. Conditionals here bind `visible`
to a plain boolean from `data`, and the order lines are flattened into one text
block rather than one component per line.
"""

from __future__ import annotations

from app.chat.flow import FLOW_VERSION

#: Meta's data-exchange contract version. Pinned rather than tracking latest,
#: for `FLOW_VERSION`'s reason: a bump can change what the endpoint must
#: return, and this JSON is only ever validated by uploading it.
DATA_API_VERSION = "3.0"

TRACK = "TRACK"
REVIEW = "REVIEW"
SUPPORT = "SUPPORT"
REVIEW_FORM = "review_form"
SUPPORT_FORM = "support_form"

#: The ratings offered. Five points, worded — a bare "4" means different things
#: to different people, and the restaurant reads these as sentences.
_RATINGS: list[dict[str, str]] = [
    {"id": "5", "title": "Excellent"},
    {"id": "4", "title": "Good"},
    {"id": "3", "title": "Fine"},
    {"id": "2", "title": "Poor"},
    {"id": "1", "title": "Bad"},
]


async def offer(db, restaurant_id: int, diner_wa_id: str, order_code: str, body: str):
    """Build the same live tracker for notifications and customer requests."""
    from sqlalchemy import select

    from app.channels import payloads
    from app.models.order import Order
    from app.models.whatsapp import WhatsAppAccount
    from app.self_delivery import tracking

    account = (await db.execute(select(WhatsAppAccount).where(
        WhatsAppAccount.restaurant_id == restaurant_id,
    ))).scalar_one_or_none()
    if account is None or not account.tracking_flow_id:
        return None
    # ⚠️ **§228, AND THIS ONE IS NOT HYPOTHETICAL.** §224 demoted restaurant
    # 15's tracker to DRAFT by repointing its endpoint, and a DRAFT is sent with
    # `draft=False` below — Meta refuses it outright. Returning None means the
    # caller sends its message without a tracker button instead of having the
    # whole send fail.
    from app.chat.flow_publish import known_draft, no_flow_key

    if known_draft(account, "tracking_flow_id") or no_flow_key(account):
        from app.chat.navigation import _flow_skipped

        # §231: the tracker is the flow this failure was FIRST found on — "every
        # restaurant's number held nothing and every tracker was undecryptable
        # from the day it was provisioned", months before anyone noticed.
        _flow_skipped(
            "tracking",
            "draft" if known_draft(account, "tracking_flow_id") else "no_key",
            restaurant_id,
        )
        return None
    order = (await db.execute(select(Order).where(
        Order.restaurant_id == restaurant_id,
        Order.diner_wa_id == diner_wa_id,
        Order.code == order_code,
    ))).scalar_one_or_none()
    if order is None:
        return None
    return payloads.flow(
        diner_wa_id, flow_id=account.tracking_flow_id,
        flow_token=tracking.mint_link(order), cta="Track order", body=body,
        screen=TRACK, data={}, live=True, draft=False,
    )


def _track_screen() -> dict:
    return {
        "id": TRACK,
        "title": "Your order",
        # Every value the message fills in. Declared with empty defaults so the
        # JSON validates on upload, where no order exists yet.
        "data": {
            "heading": {"type": "string", "__example__": "Order ND4K2P9"},
            "summary": {
                "type": "string",
                "__example__": "2× Chicken Biryani\n\nTotal ₹838",
            },
            "status": {"type": "string", "__example__": "being cooked now"},
            "track_url": {
                "type": "string",
                "__example__": "https://example.test/t/token",
            },
        },
        "layout": {
            "type": "SingleColumnLayout",
            "children": [
                {"type": "TextHeading", "text": "${data.heading}"},
                {"type": "TextSubheading", "text": "${data.status}"},
                {"type": "TextBody", "text": "${data.summary}"},
                {
                    # The way out to the live page. An `EmbeddedLink` rather
                    # than a URL printed in the body: WhatsApp renders it as a
                    # control, and a link a diner has to select out of a
                    # paragraph is one most of them will not.
                    "type": "EmbeddedLink",
                    "text": "Track your rider",
                    "on-click-action": {
                        "name": "open_url",
                        "url": "${data.track_url}",
                    },
                },
                {
                    # ⚠️ REACHABLE BEFORE THE ORDER ARRIVES, which the review
                    # deliberately is not. An order that never turned up, a
                    # rider who cannot find the door, a missing item — every
                    # one of those happens while the order is still live, and
                    # they are the whole reason somebody opens this screen.
                    "type": "EmbeddedLink",
                    "text": "Something went wrong?",
                    "on-click-action": {
                        "name": "navigate",
                        "next": {"type": "screen", "name": SUPPORT},
                        "payload": {},
                    },
                },
                {
                    "type": "Footer",
                    "label": "Leave feedback",
                    "on-click-action": {
                        "name": "navigate",
                        "next": {"type": "screen", "name": REVIEW},
                        # Nothing to carry: the submission is identified by the
                        # flow token, which travels with the message rather than
                        # through the form.
                        "payload": {},
                    },
                },
            ],
        },
    }


def _review_screen() -> dict:
    return {
        "id": REVIEW,
        "title": "How was it?",
        # ⚠️ STILL TERMINAL, THOUGH IT NOW NAVIGATES ONWARD. A screen carrying a
        # `complete` action IS an endpoint of the flow, and Meta validates that
        # — the fact that a diner can also step sideways into SUPPORT from here
        # does not make it any less a place the flow can finish. Two terminal
        # screens is the normal shape for a flow with two things to submit.
        "terminal": True,
        "layout": {
            "type": "SingleColumnLayout",
            "children": [
                {
                    "type": "Form",
                    "name": REVIEW_FORM,
                    "children": [
                        {
                            "type": "RadioButtonsGroup",
                            "name": "rating",
                            "label": "How was the food?",
                            "required": True,
                            "data-source": _RATINGS,
                        },
                        {
                            "type": "TextArea",
                            "name": "comment",
                            "label": "Anything the kitchen should know?",
                            "required": False,
                        },
                        {
                            # Below the rating, as asked, and reachable from the
                            # tracking screen too — a diner who needs support
                            # should not have to rate a meal to ask for it.
                            "type": "EmbeddedLink",
                            "text": "Report a problem instead",
                            "on-click-action": {
                                "name": "navigate",
                                "next": {"type": "screen", "name": SUPPORT},
                                "payload": {},
                            },
                        },
                        {
                            "type": "Footer",
                            "label": "Send",
                            "on-click-action": {
                                "name": "complete",
                                "payload": {
                                    "rating": "${form.rating}",
                                    "comment": "${form.comment}",
                                },
                            },
                        },
                    ],
                }
            ],
        },
    }


def _support_screen() -> dict:
    """What went wrong, in the diner's own words.

    ⚠️ ONE FIELD, AND NO CATEGORY PICKER. A dropdown of issue types would be
    faster to chart and worse to act on: the restaurant has to read the
    sentence anyway, and forcing somebody who is already annoyed to classify
    their own complaint before they can send it is how a support box goes
    unused. Classification is a thing to do later, to text that exists.
    """
    return {
        "id": SUPPORT,
        "title": "Report a problem",
        "terminal": True,
        "layout": {
            "type": "SingleColumnLayout",
            "children": [
                {
                    "type": "Form",
                    "name": SUPPORT_FORM,
                    "children": [
                        {"type": "TextHeading", "text": "What went wrong?"},
                        {
                            "type": "TextBody",
                            "text": (
                                "This goes straight to the restaurant. Tell "
                                "them what happened and they will get back to "
                                "you."
                            ),
                        },
                        {
                            "type": "TextArea",
                            "name": "issue",
                            "label": "What's the issue?",
                            "required": True,
                        },
                        {
                            "type": "Footer",
                            "label": "Send to the restaurant",
                            "on-click-action": {
                                "name": "complete",
                                "payload": {"issue": "${form.issue}"},
                            },
                        },
                    ],
                }
            ],
        },
    }


def flow_json() -> dict:
    """The Flow definition. The same JSON serves every restaurant.

    ⚠️ THE ONE FLOW IN THIS PRODUCT WITH A `data_api_version`, and therefore
    the only one that calls back. §44 declined this stack for the cart and the
    customize flow and that is still right — their data is fresh the moment the
    message goes out. An order is not: it moves for forty minutes afterwards,
    which is why there used to be four separate messages carrying the state
    this surface could not show.
    """
    return {
        "version": FLOW_VERSION,
        # Declaring this is what turns a `data_exchange` action from a
        # validation error into a call to `app/api/flows.py`.
        "data_api_version": DATA_API_VERSION,
        # Which screens may follow which. Meta validates navigation against
        # this, so a screen reachable in the layout but absent here fails at
        # upload rather than on somebody's phone.
        "routing_model": {TRACK: [REVIEW, SUPPORT], REVIEW: [SUPPORT], SUPPORT: []},
        "screens": [_track_screen(), _review_screen(), _support_screen()],
    }


def screen_data(
    *, code: str, status_label: str, lines: list[str], total: str, track_url: str
) -> dict:
    """What travels with one diner's message.

    ⚠️ THE LINES ARE ONE STRING, NOT A LIST OF COMPONENTS. Flow JSON has no
    repeater — `data-source` binds options within one component, never
    components themselves — so `app/chat/flow.py` solves the same problem with
    fixed slots and hidden extras. There is no interaction here, only reading,
    so a joined block is simpler than eight slots and has no ceiling to fall
    off.
    """
    body = "\n".join(lines)
    return {
        "heading": f"Order {code}",
        "status": status_label,
        "summary": f"{body}\n\nTotal {total}" if body else f"Total {total}",
        "track_url": track_url,
    }


# ============================================================ the live endpoint


async def exchange(db, request) -> dict:
    """Answer one call from an open tracker. `app/api/flows.py` routes here.

    ⚠️ THE ORDER IS RESOLVED FROM `flow_token` AND FROM NOTHING ELSE. That
    token is the order's own tracking credential — the same hashed value
    `/t/<token>` opens — so a forged one resolves to nothing and there is no
    path here that trusts a screen's `data` about which order it is describing.

    Every action that is not a submission answers with TRACK, freshly read.
    `INIT` is the important one: it fires when the diner opens the flow, which
    is the moment the old four-message sequence existed to cover.
    """
    from app.core.money import rupees
    from app.models.order import status_label
    from app.self_delivery import tracking

    token = request.flow_token or ""
    try:
        order = await tracking.resolve(db, token)
    except tracking.TrackingNotFound:
        # ⚠️ A SCREEN, NOT AN ERROR RESPONSE. Meta renders an error as a dead
        # end with no explanation; a screen can at least say what happened. The
        # realistic cause is a link from a very old message.
        return {
            "screen": TRACK,
            "data": _fallback("We can't find that order any more."),
        }

    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from app.models.order import Order
    from app.models.restaurant import Restaurant

    order = (
        await db.execute(
            select(Order)
            .where(Order.id == order.id)
            .options(selectinload(Order.items))
        )
    ).scalars().one()
    restaurant = await db.get(Restaurant, order.restaurant_id)

    run = await tracking.live_run(db, order.id)
    position = await tracking.position_of(db, run)
    distance = tracking.distance_to_door(order, position)

    status = status_label(order)
    if distance is not None:
        # The one live fact a Flow can express without a map: how far away.
        status = f"{status} \u00b7 about {distance} km away"
    else:
        # ⚠️ THE SAME QUESTION, ASKED OF A COURIER. `live_run` answers only for
        # the restaurant's own rider, so an aggregator delivery reached this
        # line with nothing to add and the screen said only "out for delivery"
        # — under a button labelled "Track your rider".
        #
        # ⚠️ IT GOES IN `status`, NOT A NEW DATA KEY, AND THAT IS LOAD-BEARING.
        # A screen's `data` keys are declared in the flow JSON, and this flow is
        # PUBLISHED — Meta cannot update a published flow, so a new key means a
        # new flow object and every tenant repointed at it. Four strings are
        # bound here and this reuses one of them, which keeps the whole change
        # inside the endpoint.
        rider = tracking.rider_name_of(await tracking.courier_for(db, order.id))
        if rider:
            status = f"{status} \u00b7 {rider} is on the way"

    return {
        "screen": TRACK,
        "data": screen_data(
            code=order.code,
            status_label=status,
            lines=[f"{item.qty}\u00d7 {item.name}" for item in order.items],
            total=rupees(order.total_paise),
            track_url=tracking.link_for(token),
        ),
    }


def _fallback(message: str) -> dict:
    """Every key the TRACK screen binds, so a failure still renders.

    ⚠️ A MISSING KEY IS A BLANK SCREEN, not a graceful degradation: the client
    binds `${data.summary}` and friends unconditionally, and an absent one
    renders as nothing with no error anywhere.
    """
    return {
        "heading": "Your order",
        "status": message,
        "summary": "",
        "track_url": "",
    }
