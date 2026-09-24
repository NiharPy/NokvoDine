"""Meta-shaped message payloads, shared by every provider.

Ported from `whatsapp_api.py` at the repo root, which stays exactly as it is —
README §5/§6 keep it and `agent.py` stdlib-only until App Review clears and the
webhook is cut over. This is the second home for the same rules, and
`tests/channels/test_payload_parity.py` uses that module as the oracle so the
two cannot drift while both exist.

WHY THE LIMITS LIVE HERE AND NOT IN A PROVIDER

Meta enforces hard length limits on interactive messages and **silently rejects
the whole request** if any field is over — no partial send, no useful error.
Gupshup's passthrough hands our payload to Meta unchanged, so the same limits
bind on both paths. Truncating in the shared builder rather than in each
provider means a long dish name cannot break one channel and not the other,
and it means adding a third provider inherits the clipping for free.

We truncate rather than fail. A dish called something slightly shortened is a
diner reading a slightly shortened dish name; a rejected payload is a diner
receiving silence.
"""

from __future__ import annotations

from typing import Any

# Meta's documented limits for interactive messages. Do not "round these up" —
# they are the API's, not ours.
LIST_ROW_TITLE = 24
LIST_ROW_DESC = 72
LIST_BUTTON = 20
BUTTON_TITLE = 20
BODY_TEXT = 1024
SECTION_TITLE = 24
HEADER_TEXT = 60
FOOTER_TEXT = 60
IMAGE_CAPTION = 1024
MAX_LIST_ROWS = 10
MAX_BUTTONS = 3


def clip(text: Any, limit: int) -> str:
    """Collapse whitespace, then fit within `limit`.

    The whitespace collapse matters as much as the truncation: a menu
    description with a newline in it renders as a broken row rather than a
    wrapped one, and the length Meta counts is the raw length including that
    newline.
    """
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def clip_body(value: Any, limit: int) -> str:
    """Fit a message BODY within `limit`, keeping its line breaks.

    ⚠️ NOT `clip`, AND THE DIFFERENCE WAS VISIBLE TO EVERY DINER. `clip`
    collapses whitespace because a newline inside a LIST ROW renders as a
    broken row rather than a wrapped one. A body is the opposite case:
    WhatsApp renders its newlines, and collapsing them turned the cart receipt
    into a single run-on line —

        *Your order* • 2 × Chicken Biryani — ₹838 • 1 × Butter Naan — ₹60
        Subtotal ₹898 Tax ₹44.90 *Total ₹982.90*

    — with the itemisation, the subtotal and the total all in one paragraph.
    Every `render.py` function that carefully builds a body out of `\n` was
    having that work undone on the way out.

    Trailing spaces still go: they are invisible and they count against the
    limit Meta enforces.
    """
    text = "\n".join(line.rstrip() for line in str(value).strip().splitlines())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def text(to: str, body: str) -> dict:
    return {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "text",
        "text": {"preview_url": False, "body": clip_body(body, BODY_TEXT)},
    }


def authentication_template(
    to: str, name: str, code: str, language: str = "en"
) -> dict:
    """A one-time sign-in code, as Meta's authentication category requires.

    NOT `text()`, AND THAT IS NOT A STYLE CHOICE. Free-form messages are only
    permitted inside the 24-hour customer service window (`app/messaging/
    notifier.py` explains it at length), and somebody signing in has by
    definition not just messaged us — that is what signing in means. Outside
    the window Meta accepts templates and nothing else, so a login code sent as
    text is a login code that arrives for the few owners who happen to have
    chatted recently and silently fails for everyone else.

    The authentication category has a fixed shape: the code goes in the body
    AND again in the button, where it becomes WhatsApp's one-tap copy. Both
    carry the same value; sending only one renders a button that copies
    nothing.

    The template itself must exist and be APPROVED on the sending WABA. Nothing
    in code can create that — see README §42.
    """
    parameter = {"type": "text", "text": clip(code, 32)}
    return {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "template",
        "template": {
            "name": name,
            "language": {"code": language},
            "components": [
                {"type": "body", "parameters": [parameter]},
                {
                    "type": "button",
                    "sub_type": "url",
                    "index": "0",
                    "parameters": [parameter],
                },
            ],
        },
    }


def marketing_template(
    to: str,
    name: str,
    *,
    diner_name: str,
    restaurant_name: str,
    message: str,
    language: str = "en",
) -> dict:
    """One campaign message, as an approved marketing template.

    ⚠️ **THE ONLY WAY TO REACH A DINER WHO IS NOT MID-CONVERSATION.** Free-form
    text is permitted inside Meta's 24-hour service window and nowhere else, and
    a campaign that only reached people who happened to have messaged in the
    last day would not be a campaign. `app/messaging/notifier.py` states the
    same rule from the other side, where it SKIPS rather than sends.

    ⚠️ **PARAMETER ORDER IS THE CONTRACT, AND IT IS POSITIONAL.** Meta matches
    `{{1}}`, `{{2}}`, `{{3}}` to this list by position and has no idea what any
    of them mean — so a reordering here silently addresses diners by their
    restaurant's name. `app/marketing/templates.py` fixes the same layout on
    every shape precisely so there is one order to get right; `Shape.render`
    is the local mirror of this and the test asserts they agree.

    ⚠️ AND EVERY VALUE IS CLIPPED. A body over Meta's limit is a rejected send,
    and the one field an owner controls is the one that can be any length.
    """
    return {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "template",
        "template": {
            "name": name,
            "language": {"code": language},
            "components": [
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": clip(diner_name, 60)},
                        {"type": "text", "text": clip(restaurant_name, 60)},
                        {"type": "text", "text": clip_body(message, BODY_TEXT)},
                    ],
                }
            ],
        },
    }


def static_button_template(
    to: str,
    name: str,
    *,
    body: list[str],
    language: str = "en",
) -> dict:
    """A utility template whose button URL is fixed at approval time.

    ⚠️ THE DIFFERENCE FROM `url_button_template` IS THAT NOTHING IS APPENDED,
    and getting it the wrong way round fails in opposite directions. A DYNAMIC
    button requires exactly one button parameter and errors without it; a STATIC
    one accepts none and errors if you send one. The rider's app download is
    static — every rider gets the same link — so the components carry the body
    and nothing else.

    ⚠️ AND A STATIC URL IS WHY `/api/rider/app` IS A REDIRECT. Whatever is
    registered here is frozen until Meta approves a new version, so it points at
    an endpoint this codebase controls rather than at object storage directly.
    """
    return {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "template",
        "template": {
            "name": name,
            "language": {"code": language},
            "components": [
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": clip_body(value, 1024)}
                        for value in body
                    ],
                }
            ],
        },
    }


def url_button_template(
    to: str,
    name: str,
    *,
    body: list[str],
    url_suffix: str,
    language: str = "en",
) -> dict:
    """A utility template whose button opens a link.

    WHAT THIS IS FOR. A restaurant's own delivery rider is told an order is
    ready by NOKVO, not by the restaurant — and a rider has never messaged
    NOKVO, so the 24-hour customer service window is shut before the first
    message is ever sent. Exactly `authentication_template`'s situation, with a
    link where the code was.

    ⚠️ `url_suffix` IS A SUFFIX, NOT A URL. Meta's dynamic URL button holds a
    fixed base registered with the template — `https://…/r/` — and appends one
    runtime parameter. Sending a whole URL here produces a link with the base
    twice in it, which is not an error at the API and is a dead link on a
    phone. `app/self_delivery/notify.py` passes the bare token.

    ⚠️ THE BODY PARAMETERS ARE POSITIONAL AND THE TEMPLATE OWNS THEIR ORDER.
    Meta matches `{{1}}`, `{{2}}` … by position with no names involved, so a
    template edited in the dashboard to reorder its placeholders silently
    reassigns them. That is a review cycle away from this file and cannot be
    checked from here.

    The template must exist and be APPROVED on the sending WABA. Nothing in
    code can create that — README §42.
    """
    return {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "template",
        "template": {
            "name": name,
            "language": {"code": language},
            "components": [
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": clip(value, BODY_TEXT)}
                        for value in body
                    ],
                },
                {
                    "type": "button",
                    "sub_type": "url",
                    "index": "0",
                    "parameters": [{"type": "text", "text": url_suffix}],
                },
            ],
        },
    }


def image(to: str, image_url: str, caption: str | None = None) -> dict:
    """A photo of a dish, with an optional caption.

    WhatsApp fetches the URL itself, so it must be publicly reachable over
    HTTPS — which is why the blob container is configured for public blob read
    rather than SAS links (README §14): a SAS URL expires and Meta would later
    fail to fetch an image it had already accepted.
    """
    payload: dict[str, Any] = {"link": image_url}
    if caption:
        payload["caption"] = clip(caption, IMAGE_CAPTION)
    return {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": to,
        "type": "image",
        "image": payload,
    }


def list_(
    to: str,
    header: str,
    body: str,
    button: str,
    sections: list[dict],
    footer: str | None = None,
) -> dict:
    """An interactive list.

    `sections`: [{"title": str, "rows": [{"id", "title", "description"}]}]

    The row budget is across ALL sections, not per section — ten rows total is
    the limit, and a payload that spends eleven is rejected whole. Sections are
    filled in order until the budget runs out, and an emptied section is
    dropped rather than sent with no rows.
    """
    clean: list[dict] = []
    budget = MAX_LIST_ROWS
    for section in sections:
        if budget <= 0:
            break
        rows = [
            {
                "id": row["id"],
                "title": clip(row["title"], LIST_ROW_TITLE),
                "description": clip(row.get("description", ""), LIST_ROW_DESC),
            }
            for row in section["rows"][:budget]
        ]
        if rows:
            budget -= len(rows)
            clean.append({"title": clip(section["title"], SECTION_TITLE), "rows": rows})

    interactive: dict[str, Any] = {
        "type": "list",
        "header": {"type": "text", "text": clip(header, HEADER_TEXT)},
        "body": {"text": clip_body(body, BODY_TEXT)},
        "action": {"button": clip(button, LIST_BUTTON), "sections": clean},
    }
    if footer:
        interactive["footer"] = {"text": clip(footer, FOOTER_TEXT)}

    return {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "interactive",
        "interactive": interactive,
    }


def location_request(to: str, body: str) -> dict:
    """Ask the diner to send a pin, using WhatsApp's own location button.

    ⚠️ THIS CARRIES NO PAYLOAD, WHICH IS THE WHOLE REASON THE REPLY IDS IN
    `app/platform_bot/recommend.py` CARRY COORDINATES. Meta's
    `location_request_message` has a body and nothing else — no `action`
    payload to hide a craving in, and the `location` message that comes back
    quotes this request by id but does not echo its text. So a bot that asks
    "what are you in the mood for?" and then asks for a pin has, by the time
    the pin arrives, no way to remember the craving without writing it down.
    The platform bot does not write anything down; see that module's docstring
    for what it does instead.
    """
    return {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "interactive",
        "interactive": {
            "type": "location_request_message",
            "body": {"text": clip_body(body, BODY_TEXT)},
            "action": {"name": "send_location"},
        },
    }


def buttons(
    to: str,
    body: str,
    buttons: list[dict],
    header: str | None = None,
    footer: str | None = None,
    header_image: str | None = None,
) -> dict:
    """Reply buttons. `buttons`: [{"id": str, "title": str}] — maximum of 3."""
    interactive: dict[str, Any] = {
        "type": "button",
        "body": {"text": clip_body(body, BODY_TEXT)},
        "action": {
            "buttons": [
                {
                    "type": "reply",
                    "reply": {"id": b["id"], "title": clip(b["title"], BUTTON_TITLE)},
                }
                for b in buttons[:MAX_BUTTONS]
            ]
        },
    }
    if header:
        interactive["header"] = {"type": "text", "text": clip(header, HEADER_TEXT)}
    if header_image:
        # An image header REPLACES the text one — a dish photo above its own
        # spice picker is one message instead of two, and WhatsApp renders the
        # buttons directly under the photo. Applied second on purpose, so a
        # caller passing both gets the photo.
        interactive["header"] = {"type": "image", "image": {"link": header_image}}
    if footer:
        interactive["footer"] = {"text": clip(footer, FOOTER_TEXT)}

    return {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "interactive",
        "interactive": interactive,
    }


# ----------------------------------------------------------------- catalog
#
# Product messages reference a Meta Commerce catalog by id and its products by
# `retailer_id` — nothing about the dish travels in the payload, so these stay
# tiny and there is no price here to get wrong. The catalog is the source of
# what a diner sees; `app/catalog/` is what keeps it true.
#
# All three are ordinary Meta `interactive` payloads, so they work on Gupshup's
# passthrough unchanged, exactly like the builders above.

MAX_PRODUCTS = 30
MAX_PRODUCT_SECTIONS = 10


def catalog_message(
    to: str,
    body: str,
    *,
    footer: str | None = None,
    thumbnail_product_retailer_id: str | None = None,
) -> dict:
    """The whole catalog, behind a "View catalog" button.

    THIS IS THE ANSWER TO THE TEN-ROW CEILING. `list_()` above caps at ten rows
    across all sections and truncates silently, so a restaurant with ten or more
    categories loses its last one (README §35). A catalog message has no such
    limit — the diner browses the entire menu inside WhatsApp, with photos and
    prices, and fills a cart themselves.

    `thumbnail_product_retailer_id` picks which product's photo heads the
    message. Worth setting to something appetising; WhatsApp chooses arbitrarily
    otherwise.
    """
    action: dict[str, Any] = {"name": "catalog_message"}
    if thumbnail_product_retailer_id:
        action["parameters"] = {
            "thumbnail_product_retailer_id": thumbnail_product_retailer_id
        }

    interactive: dict[str, Any] = {
        "type": "catalog_message",
        "body": {"text": clip_body(body, BODY_TEXT)},
        "action": action,
    }
    if footer:
        interactive["footer"] = {"text": clip(footer, FOOTER_TEXT)}

    return {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": to,
        "type": "interactive",
        "interactive": interactive,
    }


def product(
    to: str,
    catalog_id: str,
    retailer_id: str,
    *,
    body: str | None = None,
    footer: str | None = None,
) -> dict:
    """A Single Product Message — one dish, with its photo and price."""
    interactive: dict[str, Any] = {
        "type": "product",
        "action": {
            "catalog_id": catalog_id,
            "product_retailer_id": retailer_id,
        },
    }
    if body:
        interactive["body"] = {"text": clip(body, BODY_TEXT)}
    if footer:
        interactive["footer"] = {"text": clip(footer, FOOTER_TEXT)}

    return {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": to,
        "type": "interactive",
        "interactive": interactive,
    }


def product_list(
    to: str,
    header: str,
    body: str,
    catalog_id: str,
    sections: list[dict],
    footer: str | None = None,
) -> dict:
    """A Multi-Product Message — a curated selection, shown inline.

    `sections`: [{"title": str, "retailer_ids": [str]}]

    Meta caps this at 30 products across at most 10 sections, and — as with
    `list_()` — the budget is across ALL sections rather than per section, and
    an over-budget payload is rejected whole. Same discipline: fill in order,
    drop an emptied section rather than sending it with no products.

    For "the entire menu" use `catalog_message` instead. This is for a subset a
    diner asked about, where showing the dishes beats sending them browsing.
    """
    clean: list[dict] = []
    budget = MAX_PRODUCTS
    for section in sections[:MAX_PRODUCT_SECTIONS]:
        if budget <= 0:
            break
        ids = [
            {"product_retailer_id": rid}
            for rid in section["retailer_ids"][:budget]
        ]
        if ids:
            budget -= len(ids)
            clean.append(
                {
                    "title": clip(section["title"], SECTION_TITLE),
                    "product_items": ids,
                }
            )

    interactive: dict[str, Any] = {
        "type": "product_list",
        "header": {"type": "text", "text": clip(header, HEADER_TEXT)},
        "body": {"text": clip_body(body, BODY_TEXT)},
        "action": {"catalog_id": catalog_id, "sections": clean},
    }
    if footer:
        interactive["footer"] = {"text": clip(footer, FOOTER_TEXT)}

    return {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": to,
        "type": "interactive",
        "interactive": interactive,
    }


def mark_read(message_id: str) -> dict:
    return {
        "messaging_product": "whatsapp",
        "status": "read",
        "message_id": message_id,
    }


# --------------------------------------------------------------- reply bridge
#
# `agent.py` and `ReplyComposer` both speak a small internal reply vocabulary —
# {"kind": "text" | "list" | "buttons" | "image", ...}. `webhook.py:dispatch`
# switches on it today. Putting that switch here means the FastAPI inbound path
# and the stdlib one cannot disagree about what a reply renders to, and that a
# new reply kind is added in one place.

_UNSUPPORTED = object()


def from_reply(to: str, reply: dict) -> dict:
    """Render one composer reply into a Meta payload.

    Raises `ValueError` on an unknown kind rather than dropping it. A reply the
    agent produced and nobody sent is silence to a diner who asked for food,
    which README §23 records as the failure mode worth being loud about.
    """
    kind = reply.get("kind")

    if kind == "text":
        return text(to, reply["body"])
    if kind == "image":
        return image(to, reply["image"], reply.get("body"))
    if kind == "list":
        return list_(
            to,
            reply["header"],
            reply["body"],
            reply["button"],
            reply["sections"],
            reply.get("footer"),
        )
    if kind == "buttons":
        return buttons(
            to,
            reply["body"],
            reply["buttons"],
            reply.get("header"),
            reply.get("footer"),
            reply.get("image"),
        )

    raise ValueError(f"unknown reply kind {kind!r}")


# ------------------------------------------------------------------- flows
#
# A Flow is the only WhatsApp surface that escapes the three-button ceiling:
# a real form, many rows, one submit. `flow_action_payload.data` is what makes
# a STATIC flow personal — the diner's own cart travels with the message, so no
# Flow Endpoint and no encryption are needed to show live data.


def flow(
    to: str,
    *,
    flow_id: str,
    flow_token: str,
    cta: str,
    body: str,
    screen: str,
    data: dict,
    footer: str | None = None,
    draft: bool = False,
    live: bool = False,
) -> dict:
    """An interactive Flow message.

    `flow_token` comes back untouched in the `nfm_reply`, and is the ONLY thing
    tying a submitted form to the cart it was rendered from. It must be minted
    per send and stored, never derived from something guessable.

    `draft=True` sends an unpublished flow. Meta delivers those only to people
    holding a role on the app, which is what makes a draft testable before
    publishing clears.
    """
    # ⚠️ `data_exchange` TAKES NO `flow_action_payload` AT ALL. Not an empty
    # one, not a screen-only one — Meta rejects the key's PRESENCE:
    #
    #   (#131009) Parameter value is not valid
    #   Unexpected key "flow_action_payload" when "flow_action" is
    #   "data_exchange".
    #
    # This shipped with `{"screen": screen}` on the reasoning that a
    # data_exchange open "carries no baked DATA — the endpoint answers with
    # it". The data half was right and the conclusion was half-applied: the
    # endpoint answers with the SCREEN too, from its INIT reply, so there is
    # nothing left for this key to carry. Every endpoint-backed flow — v2 from
    # the day it was published, v3 from the day it was — failed at the wire on
    # this, and the failure was invisible because §103's ladder caught it and
    # degraded to the next surface. A fallback that works is how a broken rung
    # stays broken for weeks.
    #
    # `screen` is still accepted and still used by `navigate`. For a live flow
    # the entry screen is recorded on the session and rebuilt in the
    # endpoint's INIT handler — see `order_flow_v3._entry`.
    action_payload: dict[str, Any] | None = None if live else {
        "screen": screen, "data": data
    }

    interactive: dict[str, Any] = {
        "type": "flow",
        "body": {"text": clip_body(body, BODY_TEXT)},
        "action": {
            "name": "flow",
            "parameters": {
                "flow_message_version": "3",
                "flow_token": flow_token,
                "flow_id": flow_id,
                "flow_cta": clip(cta, BUTTON_TITLE),
                # ⚠️ `data_exchange` MEANS META CALLS US WHEN IT OPENS, and
                # `navigate` means it renders what is in this payload. The
                # difference is whether the screen can be out of date by the
                # time somebody looks at it — which for an order that moves for
                # forty minutes is the whole question. See
                # `app/chat/tracking_flow.py`; every other flow here is
                # `navigate` and should stay that way.
                "flow_action": "data_exchange" if live else "navigate",
                **({} if action_payload is None
                   else {"flow_action_payload": action_payload}),
                **({"mode": "draft"} if draft else {}),
            },
        },
    }
    if footer:
        interactive["footer"] = {"text": clip(footer, FOOTER_TEXT)}

    return {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": to,
        "type": "interactive",
        "interactive": interactive,
    }
