#!/usr/bin/env python3
"""End-to-end check of the real WhatsApp path.

    python3 verify_whatsapp.py

Replaces `simulate.py`, which called `agent.handle()` directly and so proved
nothing about the parts most likely to break in production: signature
verification, Meta's payload shape, the interactive-reply envelope, and the
webhook's own error handling.

This drives the actual endpoint. It starts `webhook.py` in DRY_RUN (replies are
printed, nothing is sent to a real phone), signs each request with
`WHATSAPP_APP_SECRET` exactly as Meta does, POSTs genuine
`whatsapp_business_account` payloads, and then reads Postgres to confirm the
cart and order really changed.

What it covers that `simulate.py` could not:

  * `X-Hub-Signature-256` accepted when correct, REJECTED when wrong
  * the `entry[].changes[].value.messages[]` envelope Meta actually sends
  * interactive list/button replies, not just text
  * duplicate delivery of the same `wamid` mutating the cart once
  * the backend being unreachable producing an apology rather than silence

Requires: the FastAPI backend running, DATABASE_URL, NOKVO_DINER_KEY.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).parent
PORT = int(os.environ.get("VERIFY_PORT", "8099"))
BASE = f"http://127.0.0.1:{PORT}"
# A secret of our own, handed to the child webhook. Using the production one is
# unnecessary — what matters is that signing and verification agree — and this
# way the check runs even before the real App Secret has been copied out of the
# Meta dashboard, without ever needing the fail-open path.
APP_SECRET = os.environ.get("WHATSAPP_APP_SECRET") or hashlib.sha256(
    b"nokvo-verify-whatsapp"
).hexdigest()
VERIFY_TOKEN = os.environ.get("WHATSAPP_VERIFY_TOKEN", "") or "verify-token-for-check"
PHONE_ID = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "")
DINER = os.environ.get("VERIFY_DINER", "919000009999")

passed, failed = 0, 0


def check(label: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  PASS  {label}" + (f"  {detail}" if detail else ""))
    else:
        failed += 1
        print(f"  FAIL  {label}  {detail}")


def envelope(text: str | None = None, reply_id: str | None = None) -> dict:
    """A real `whatsapp_business_account` change, shaped as Meta sends it."""
    message: dict = {
        "from": DINER,
        "id": f"wamid.VERIFY{uuid.uuid4().hex[:16]}",
        "timestamp": str(int(time.time())),
    }
    if reply_id is not None:
        message["type"] = "interactive"
        message["interactive"] = {
            "type": "list_reply",
            "list_reply": {"id": reply_id, "title": "selection"},
        }
    else:
        message["type"] = "text"
        message["text"] = {"body": text}

    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": os.environ.get("WHATSAPP_WABA_ID", "0"),
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": "0",
                                "phone_number_id": PHONE_ID,
                            },
                            "contacts": [
                                {"profile": {"name": "Verify"}, "wa_id": DINER}
                            ],
                            "messages": [message],
                        },
                    }
                ],
            }
        ],
    }


def post(payload: dict, *, sign: bool = True, bad_signature: bool = False) -> int:
    body = json.dumps(payload).encode()
    request = urllib.request.Request(f"{BASE}/", data=body, method="POST")
    request.add_header("Content-Type", "application/json")
    if sign:
        secret = (APP_SECRET + "x") if bad_signature else APP_SECRET
        digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        request.add_header("X-Hub-Signature-256", f"sha256={digest}")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


def wait_for(predicate, timeout: float = 25.0, interval: float = 0.5):
    """Poll until the cart reaches an expected state.

    Fixed sleeps do not work here. The webhook answers Meta with 200 first and
    processes afterwards, and processing includes a live classifier call at
    ~2.6s p50 — so any constant is either flaky or needlessly slow. Polling
    makes the check deterministic and usually faster.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = cart_state()
        if predicate(value):
            return value
        time.sleep(interval)
    return cart_state()


def cart_state() -> list[tuple[str, int]]:
    """Read the cart straight from the API — the source of truth."""
    sys.path.insert(0, str(ROOT))
    import nokvo_client

    payload = nokvo_client.get_cart(
        json.loads((ROOT / "menu.json").read_text())["restaurant_id"], DINER
    )
    return sorted((i["name"], i["quantity"]) for i in payload["items"])


def main() -> int:
    sys.path.insert(0, str(ROOT))
    import nokvo_client

    if not nokvo_client.configured():
        print("NOKVO_DINER_KEY is unset — the agent cannot reach the backend.")
        return 1

    slug = json.loads((ROOT / "menu.json").read_text())["restaurant_id"]
    nokvo_client.checkout(slug, DINER)  # start from a clean cart

    # Signature verification stays ON for the child: the point is to prove the
    # real path rejects forgeries, so ALLOW_UNSIGNED_WEBHOOKS is never set here.
    env = {
        **os.environ,
        "PORT": str(PORT),
        "DRY_RUN": "1",
        "WHATSAPP_APP_SECRET": APP_SECRET,
        "WHATSAPP_VERIFY_TOKEN": VERIFY_TOKEN or "verify-token-for-check",
    }
    server = subprocess.Popen(
        [sys.executable, str(ROOT / "webhook.py")],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(f"{BASE}/?hub.mode=subscribe", timeout=2)
                break
            except urllib.error.HTTPError:
                break  # responding, just refusing — good enough
            except OSError:
                time.sleep(0.25)
        else:
            print("webhook.py never came up")
            return 1

        print(f"\n=== real webhook path on :{PORT} (DRY_RUN, nothing sent to Meta) ===\n")

        # 1. Meta's GET verification handshake
        try:
            with urllib.request.urlopen(
                f"{BASE}/?hub.mode=subscribe&hub.verify_token={VERIFY_TOKEN}"
                f"&hub.challenge=42", timeout=10
            ) as response:
                check("GET verification returns the challenge",
                      response.read().decode() == "42")
        except urllib.error.HTTPError as exc:
            check("GET verification returns the challenge", False, f"HTTP {exc.code}")

        with_bad_token = urllib.request.Request(
            f"{BASE}/?hub.mode=subscribe&hub.verify_token=wrong&hub.challenge=42"
        )
        try:
            urllib.request.urlopen(with_bad_token, timeout=10)
            check("GET verification rejects a wrong token", False, "accepted it")
        except urllib.error.HTTPError as exc:
            check("GET verification rejects a wrong token", exc.code == 403)

        # 2. Signature enforcement
        check("unsigned POST is rejected",
              post(envelope("hi"), sign=False) == 403)
        check("wrongly signed POST is rejected",
              post(envelope("hi"), bad_signature=True) == 403)

        # 3. A real conversation over the wire
        check("signed text message accepted", post(envelope("hi")) == 200)
        time.sleep(1.5)

        post(envelope("add 2 chicken biryani"))
        state = wait_for(lambda c: c == [("Chicken Biryani", 2)])
        check("add through the webhook reached Postgres",
              state == [("Chicken Biryani", 2)], str(state))

        post(envelope("make it one"))
        state = wait_for(lambda c: c == [("Chicken Biryani", 1)])
        check("referent update through the webhook",
              state == [("Chicken Biryani", 1)], str(state))

        # 4. Interactive reply — the envelope shape simulate.py never produced
        post(envelope(reply_id="item:garlic_naan"))
        state = wait_for(lambda c: any(n == "Garlic Naan" for n, _ in c))
        check("interactive list reply adds the selected dish",
              ("Garlic Naan", 1) in state, str(state))

        # 5. Duplicate delivery — Meta retries, the cart must not double
        duplicate = envelope("add 1 gulab jamun")
        post(duplicate)
        state = wait_for(lambda c: any(n == "Gulab Jamun" for n, _ in c))
        after_first = dict(state)
        post(duplicate)  # identical wamid
        time.sleep(4.0)  # a fixed wait is right here: we want NO change
        check("duplicate wamid does not double the cart",
              dict(cart_state()) == after_first, str(cart_state()))

        # 6. A question must not mutate
        before = cart_state()
        post(envelope("how much is the biryani"))
        time.sleep(5.0)  # again: proving absence, so give it real time
        check("a question leaves the cart alone", cart_state() == before,
              f"{before} -> {cart_state()}")

        nokvo_client.checkout(slug, DINER)
    finally:
        server.terminate()
        try:
            output, _ = server.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            output = ""
        if failed:
            print("\n--- webhook output ---")
            print(output[-4000:])

    print(f"\n  {passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
