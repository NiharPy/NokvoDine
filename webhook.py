#!/usr/bin/env python3
"""
NOKVO Dine — WhatsApp webhook receiver and agent dispatcher.

Stdlib only. No dependencies.

  GET  /webhook  -> Meta's verification handshake (hub.challenge)
  POST /webhook  -> inbound messages and delivery statuses

Inbound diner messages are routed to agent.handle(), whose replies are sent
back through the Cloud API. Console output is formatted large and plain so it
stays legible in a screen recording.

Run:
    python3 webhook.py
"""

import hashlib
import hmac
import json
import os
import sys
import threading
import traceback
from collections import OrderedDict
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import agent
import nokvo_client
import whatsapp_api

PORT = int(os.environ.get("PORT", "8080"))
VERIFY_TOKEN = os.environ.get("WHATSAPP_VERIFY_TOKEN", "nokvo_dine_verify")
APP_SECRET = os.environ.get("WHATSAPP_APP_SECRET", "")
# Opt-in, never a default. See `verify_signature`.
ALLOW_UNSIGNED = os.environ.get("ALLOW_UNSIGNED_WEBHOOKS", "") == "1"
DRY_RUN = os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes")

WIDTH = 78

# Meta retries any webhook it doesn't get a fast 200 for, so the same message
# can arrive more than once.
#
# This in-memory table is now only a REPLY suppressor, not the correctness
# mechanism. Deduplication that actually protects cart state lives in Postgres
# (`processed_messages.provider_message_id`, unique) and is applied inside
# `/api/diner/message` — the only place that can be authoritative, because this
# dict is empty after a restart and private to one replica.
#
# It is kept because it is still useful: it stops a duplicate delivery costing
# a router call and a second identical WhatsApp reply in the common case where
# the retry hits the same process.
_seen = OrderedDict()
_seen_lock = threading.Lock()
SEEN_MAX = 2000

# What a diner is told when the ordering backend cannot be reached. Deliberately
# not "try again" phrasing that implies their message was understood — it was
# not processed at all, and their cart is untouched.
BACKEND_DOWN_REPLY = (
    "Sorry — I couldn't reach the kitchen system just then. "
    "Nothing has changed in your cart. Please send that again in a moment."
)


def already_replied(message_id):
    """Cheap local check. Postgres is what guarantees exactly-once mutation."""
    with _seen_lock:
        if message_id in _seen:
            return True
        _seen[message_id] = True
        while len(_seen) > SEEN_MAX:
            _seen.popitem(last=False)
        return False


def banner(title, char="="):
    print()
    print(char * WIDTH)
    print(f"  {title}")
    print(char * WIDTH)


def field(label, value):
    print(f"  {label:<18} {value}")


def stamp(ts):
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%H:%M:%S")
    except (TypeError, ValueError):
        return str(ts)


def verify_signature(raw_body, header):
    """Validate X-Hub-Signature-256.

    FAILS CLOSED. This used to return True whenever `WHATSAPP_APP_SECRET` was
    unset — and it was unset, on an endpoint already subscribed in Meta and
    exposed through a public tunnel. Anyone who learned the URL could POST a
    forged `messages` payload and place orders, empty carts, or check out as
    another diner. An unset secret is not "signature checking is off", it is
    "this endpoint is open".

    `ALLOW_UNSIGNED_WEBHOOKS=1` is the deliberate local-development escape
    hatch. It is loud at startup and must never be set anywhere Meta can reach.
    """
    if not APP_SECRET:
        return ALLOW_UNSIGNED
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(APP_SECRET.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[len("sha256="):])


# ------------------------------------------------------------------ outbound
def dispatch(to, messages):
    for msg in messages:
        kind = msg["kind"]
        preview = (msg.get("body") or "")[:70].replace("\n", " ⏎ ")
        if msg.get("image"):
            preview = f"[photo] {preview}"
        print(f"  → [{kind}] {preview}")

        if DRY_RUN:
            continue

        try:
            if kind == "text":
                whatsapp_api.send_text(to, msg["body"])
            elif kind == "list":
                whatsapp_api.send_list(
                    to,
                    msg["header"],
                    msg["body"],
                    msg["button"],
                    msg["sections"],
                    msg.get("footer"),
                )
            elif kind == "buttons":
                whatsapp_api.send_buttons(
                    to,
                    msg["body"],
                    msg["buttons"],
                    msg.get("header"),
                    msg.get("footer"),
                    msg.get("image"),
                )
            elif kind == "image":
                whatsapp_api.send_image(to, msg["image"], msg.get("body"))
        except whatsapp_api.WhatsAppError as exc:
            print(f"  !! send failed: {exc}")


# ------------------------------------------------------------------ inbound
def describe_and_route(msg, contacts):
    sender = msg.get("from", "unknown")
    name = next(
        (c.get("profile", {}).get("name", "") for c in contacts
         if c.get("wa_id") == sender),
        "",
    )

    banner("INBOUND MESSAGE FROM DINER")
    field("From", f"{sender}{f'  ({name})' if name else ''}")
    field("Message ID", msg.get("id", ""))
    field("Received", stamp(msg.get("timestamp")))
    field("Type", msg.get("type", ""))

    if already_replied(msg.get("id", "")):
        print("\n  (duplicate delivery — already replied in this process)\n")
        return

    text = None
    reply_id = None
    mtype = msg.get("type")

    if mtype == "text":
        text = msg.get("text", {}).get("body", "")
        print()
        print(f'  TEXT:  "{text}"')
    elif mtype == "interactive":
        interactive = msg.get("interactive", {})
        itype = interactive.get("type", "")
        reply = interactive.get(itype, {})
        reply_id = reply.get("id")
        print()
        field("Selection", reply.get("title", ""))
        field("Payload ID", reply_id)
    elif mtype == "button":
        text = msg.get("button", {}).get("text", "")
        print()
        field("Button text", text)
    else:
        print(f"\n  (unsupported type '{mtype}' — not routed)\n")
        return

    if not DRY_RUN and msg.get("id"):
        try:
            whatsapp_api.mark_read(msg["id"])
        except whatsapp_api.WhatsAppError:
            pass

    print()
    print("  ── NOKVO agent replying ──")
    try:
        replies = agent.handle(
            sender, text=text, reply_id=reply_id, message_id=msg.get("id")
        )
    except nokvo_client.CartAPIError as exc:
        # The backend is unreachable or refused. The agent deliberately has no
        # local fallback — a second cart in this process is the bug we removed —
        # so the honest response is to say so.
        #
        # This must not be allowed to escape: Meta already has its 200, so there
        # is no retry coming, and an unhandled exception here means the diner is
        # left with silence after asking for food.
        banner("BACKEND UNAVAILABLE", char="!")
        print(f"  {exc}\n")
        dispatch(sender, [{"kind": "text", "body": BACKEND_DOWN_REPLY}])
        return
    except Exception as exc:  # noqa: BLE001 — same reasoning, wider net
        banner("AGENT ERROR", char="!")
        traceback.print_exc()
        dispatch(sender, [{"kind": "text", "body": BACKEND_DOWN_REPLY}])
        return

    dispatch(sender, replies)
    print()


def describe_status(st):
    banner(f"DELIVERY STATUS: {st.get('status', '').upper()}", char="-")
    field("Message ID", st.get("id", ""))
    field("Recipient", st.get("recipient_id", ""))
    field("At", stamp(st.get("timestamp")))
    conv = st.get("conversation", {})
    if conv:
        field("Conversation", conv.get("id", ""))
        if conv.get("origin"):
            field("Origin type", conv["origin"].get("type", ""))
    pricing = st.get("pricing", {})
    if pricing:
        field("Billable", pricing.get("billable", ""))
        field("Category", pricing.get("category", ""))
    print()


def handle_payload(payload):
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            contacts = value.get("contacts", [])

            for msg in value.get("messages", []):
                describe_and_route(msg, contacts)
            for st in value.get("statuses", []):
                describe_status(st)

            if not value.get("messages") and not value.get("statuses"):
                banner("OTHER WEBHOOK EVENT", char="-")
                print(json.dumps(value, indent=2)[:800])
                print()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body=b""):
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self._send(200, b"ok")
            return

        qs = parse_qs(parsed.query)
        mode = qs.get("hub.mode", [""])[0]
        token = qs.get("hub.verify_token", [""])[0]
        challenge = qs.get("hub.challenge", [""])[0]

        if mode == "subscribe" and token == VERIFY_TOKEN:
            banner("WEBHOOK VERIFIED BY META")
            field("Mode", mode)
            field("Challenge", challenge)
            print()
            self._send(200, challenge.encode("utf-8"))
        else:
            banner("WEBHOOK VERIFICATION FAILED", char="!")
            field("Token received", token or "(none)")
            field("Token expected", VERIFY_TOKEN)
            print()
            self._send(403, b"verification failed")

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""

        if not verify_signature(raw, self.headers.get("X-Hub-Signature-256", "")):
            banner("REJECTED: BAD SIGNATURE", char="!")
            print("  X-Hub-Signature-256 did not match WHATSAPP_APP_SECRET.\n")
            self._send(403, b"bad signature")
            return

        # Ack immediately — Meta retries on non-200 and disables endpoints
        # that keep failing. Processing happens after the response.
        self._send(200, b"EVENT_RECEIVED")

        try:
            handle_payload(json.loads(raw.decode("utf-8")))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            banner("MALFORMED PAYLOAD", char="!")
            print(f"  {exc}\n")
        except Exception:  # noqa: BLE001
            # Last line of defence. The 200 has already gone out, so anything
            # escaping here is a message the diner never gets an answer to and
            # Meta will never redeliver. Log it loudly; never crash the server.
            banner("UNHANDLED WEBHOOK ERROR", char="!")
            traceback.print_exc()


def main():
    sys.stdout.reconfigure(line_buffering=True)

    banner("NOKVO DINE — RESTAURANT AGENT")
    field("Restaurant", agent.MENU["name"])
    field("Restaurant ID", agent.MENU["restaurant_id"])
    field("Menu items", sum(len(c["items"]) for c in agent.MENU["categories"]))
    field("Port", PORT)
    field("Verify token", VERIFY_TOKEN)
    if APP_SECRET:
        field("Signature check", "ON — X-Hub-Signature-256 enforced")
    elif ALLOW_UNSIGNED:
        field("Signature check", "!! DISABLED via ALLOW_UNSIGNED_WEBHOOKS=1")
    else:
        field("Signature check", "FAIL-CLOSED — no APP_SECRET, all POSTs rejected")
    # Routing moved to the backend's IntentRouter (gpt-5.4-nano, 1,500-case
    # benchmark). This process no longer classifies anything, so reporting a
    # local model here would be describing a code path that no longer runs.
    field("Intent routing", f"backend IntentRouter @ {nokvo_client.API_URL}")
    field(
        "Cart / orders",
        "Postgres via /api/diner" if nokvo_client.configured()
        else "NOT CONFIGURED — set NOKVO_DINER_KEY",
    )
    if DRY_RUN:
        field("Mode", "DRY RUN — replies printed, nothing sent")
    print()
    if not APP_SECRET and not ALLOW_UNSIGNED:
        print("  !! WHATSAPP_APP_SECRET is unset. Every POST will be rejected.")
        print("     Copy the App Secret from the Meta App Dashboard")
        print("     (App settings > Basic > App Secret) into .env.")
        print("     For local testing only: ALLOW_UNSIGNED_WEBHOOKS=1")
        print()
    elif ALLOW_UNSIGNED and not APP_SECRET:
        print("  !! SIGNATURE VERIFICATION IS OFF (ALLOW_UNSIGNED_WEBHOOKS=1).")
        print("     Anyone who can reach this URL can forge diner messages.")
        print("     Never set this where Meta — or the internet — can reach you.")
        print()
    if not nokvo_client.configured():
        print("  !! NOKVO_DINER_KEY is unset. Every message will fail: the agent")
        print("     has no local cart and will not invent one. Set it before")
        print("     pointing Meta at this endpoint.")
        print()
    print("  Waiting for Meta. Point your ngrok tunnel at this port.")
    print()

    try:
        ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        print("\n  Stopped.\n")
        sys.exit(0)


if __name__ == "__main__":
    main()
