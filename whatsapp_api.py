"""
WhatsApp Cloud API client. Stdlib only.

Covers the message types the NOKVO Dine restaurant agent needs: text,
interactive lists, and reply buttons.

Meta enforces hard length limits on interactive messages and silently rejects
the whole request if any field is over. We truncate rather than fail, so a long
dish name never breaks a live demo.
"""

import json
import os
import urllib.error
import urllib.request

GRAPH_VERSION = os.environ.get("GRAPH_VERSION", "v23.0")

# Meta's documented limits for interactive messages.
LIST_ROW_TITLE = 24
LIST_ROW_DESC = 72
LIST_BUTTON = 20
BUTTON_TITLE = 20
BODY_TEXT = 1024
MAX_LIST_ROWS = 10
MAX_BUTTONS = 3


class WhatsAppError(Exception):
    pass


def _clip(text, limit):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _config():
    token = os.environ.get("WHATSAPP_ACCESS_TOKEN", "")
    phone_id = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "")
    if not token or not phone_id:
        raise WhatsAppError(
            "WHATSAPP_ACCESS_TOKEN and WHATSAPP_PHONE_NUMBER_ID must be set"
        )
    return token, phone_id


def _post(payload):
    token, phone_id = _config()
    url = f"https://graph.facebook.com/{GRAPH_VERSION}/{phone_id}/messages"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise WhatsAppError(f"HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise WhatsAppError(f"network error: {exc.reason}") from exc


def send_text(to, body):
    return _post(
        {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "text",
            "text": {"preview_url": False, "body": _clip(body, BODY_TEXT)},
        }
    )


def send_image(to, image_url, caption=None):
    """Send a photo of a dish, with an optional caption.

    WhatsApp fetches the URL itself, so it must be publicly reachable over
    HTTPS — which is exactly why the blob container is configured for public
    blob read rather than SAS links (README §14): a SAS URL expires and Meta
    would later fail to fetch an image it had already accepted.

    Caption limit is 1024 characters; anything longer is rejected outright
    rather than truncated by Meta.
    """
    payload = {"link": image_url}
    if caption:
        payload["caption"] = _clip(caption, 1024)
    return _post(
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "image",
            "image": payload,
        }
    )


def send_list(to, header, body, button, sections, footer=None):
    """
    sections: [{"title": str, "rows": [{"id","title","description"}]}]

    Total rows across all sections cannot exceed 10.
    """
    clean, budget = [], MAX_LIST_ROWS
    for section in sections:
        if budget <= 0:
            break
        rows = []
        for row in section["rows"][:budget]:
            rows.append(
                {
                    "id": row["id"],
                    "title": _clip(row["title"], LIST_ROW_TITLE),
                    "description": _clip(row.get("description", ""), LIST_ROW_DESC),
                }
            )
        if rows:
            budget -= len(rows)
            clean.append({"title": _clip(section["title"], 24), "rows": rows})

    interactive = {
        "type": "list",
        "header": {"type": "text", "text": _clip(header, 60)},
        "body": {"text": _clip(body, BODY_TEXT)},
        "action": {"button": _clip(button, LIST_BUTTON), "sections": clean},
    }
    if footer:
        interactive["footer"] = {"text": _clip(footer, 60)}

    return _post(
        {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "interactive",
            "interactive": interactive,
        }
    )


def send_buttons(to, body, buttons, header=None, footer=None, header_image=None):
    """buttons: [{"id": str, "title": str}] — maximum of 3."""
    interactive = {
        "type": "button",
        "body": {"text": _clip(body, BODY_TEXT)},
        "action": {
            "buttons": [
                {
                    "type": "reply",
                    "reply": {
                        "id": b["id"],
                        "title": _clip(b["title"], BUTTON_TITLE),
                    },
                }
                for b in buttons[:MAX_BUTTONS]
            ]
        },
    }
    if header:
        interactive["header"] = {"type": "text", "text": _clip(header, 60)}
    if header_image:
        # An image header replaces the text one — a dish photo above its own
        # spice picker is one message instead of two, and WhatsApp renders the
        # buttons directly under the photo.
        interactive["header"] = {"type": "image", "image": {"link": header_image}}
    if footer:
        interactive["footer"] = {"text": _clip(footer, 60)}

    return _post(
        {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "interactive",
            "interactive": interactive,
        }
    )


def mark_read(message_id):
    return _post(
        {
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": message_id,
        }
    )
