"""The diner's order tracker, as a WhatsApp Flow.

TWO SCREENS. `TRACK` is the order as it stood when the message was sent, plus a
link out to a live page. `REVIEW` is a rating and a comment.

⚠️ STATIC, NOT DATA-EXCHANGE — THE SAME ARCHITECTURE `app/chat/flow.py` CHOSE
AND FOR THE SAME REASON. Everything the diner sees is baked into the message at
send time; nothing is fetched while the form is open. So there is no encrypted
endpoint, no RSA keypair, no key rotation and no health check to own.

⚠️ WHICH IS WHY THE LIVE PART IS A LINK AND NOT A SCREEN. Flow JSON has no map
component at all, and a static flow could not refresh a position even if it did
— so "where is my rider" is answered at `/t/<token>`, in a browser, where a map
can actually be drawn. What stays in the flow is what a flow is good at: the
summary a diner glances at, and a form they fill in once. Trying to do the live
part here would buy the entire encryption stack in exchange for a position
rendered as a sentence.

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
    """The Flow definition. Static — the same JSON serves every restaurant."""
    return {
        "version": FLOW_VERSION,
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
