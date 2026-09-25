"""The templates NOKVO sends from its OWN number, and how they get created.

    python -m app.messaging.platform_templates show   rider-app
    python -m app.messaging.platform_templates submit rider-app
    python -m app.messaging.platform_templates status new-order
    python -m app.messaging.platform_templates whoami

⚠️ A REGISTRY RATHER THAN A MODULE PER TEMPLATE. This began as one file for the
rider's app invite; the owner's new-order alert needs the same WABA discovery,
the same submit, the same read-back and the same "already exists is not a
failure" handling. A second copy of all that is two places for Meta's contract
to be remembered differently.

⚠️ **README §42 SAID NOTHING IN CODE CAN CREATE A TEMPLATE, AND THAT WAS ABOUT
A CUSTOMER'S WABA.** `self_delivery_template` is registered by hand because it
lives on whichever WABA a restaurant brought with them, and NOKVO has no
standing to write there. This one lives on NOKVO's OWN platform WABA, which
NOKVO's own token administers — so the submission is automatable, and a template
that has to be re-created by hand after every change is a template nobody
changes.

⚠️ **THE WABA ID IS DISCOVERED, NOT CONFIGURED.** Sending needs only the phone
number id; creating a template needs the account behind it, and adding a fourth
Meta identifier to the environment is a fourth thing to get wrong — README §65
records what the third one cost. A system user token carries its own
`granular_scopes`, each listing the WABAs it may act on, so the token answers
the question itself. `platform_waba_id` overrides it when that is wrong.
"""

from __future__ import annotations

import asyncio
import json
import sys

import httpx

from app.core.config import settings

GRAPH = "https://graph.facebook.com/v23.0"
TIMEOUT = 30.0

#: Names used when the matching setting is unset, so `submit` has something to
#: create before anything is configured to send with it.
DEFAULTS = {
    "rider-app": "nokvo_rider_app",
    "new-order": "nokvo_new_order",
}


def name(key: str) -> str:
    configured = {
        "rider-app": settings.rider_app_template,
        "new-order": settings.new_order_template,
    }.get(key) or ""
    return configured or DEFAULTS[key]


def language(key: str) -> str:
    configured = {
        "rider-app": settings.rider_app_template_language,
        "new-order": settings.new_order_template_language,
    }.get(key) or ""
    return configured or "en"


def console_url() -> str:
    """Where the owner's alert button lands: the order board."""
    return f"{settings.public_base_url.rstrip('/')}/orders"


def download_url() -> str:
    """Where the button points. ⚠️ THIS ENDPOINT, NEVER OBJECT STORAGE.

    A template's button URL is frozen until Meta approves a new version, so it
    must name something this codebase can re-point. `/api/rider/app` is a 302
    for exactly that reason — the bucket, the region and the object key can all
    move without a review cycle.
    """
    return f"{settings.public_base_url.rstrip('/')}/api/rider/app"


def rider_app_template() -> dict:
    """The rider's app invite.

    ⚠️ CATEGORY IS A REQUEST, NOT A DECISION. Meta re-categorises on review and
    may call this MARKETING, which costs more per conversation and carries
    per-user marketing limits. `status` prints what Meta actually decided.

    ⚠️ THE BODY PARAMETERS ARE POSITIONAL: rider first, restaurant second.
    Editing this template in the dashboard to reorder them silently reassigns
    them.
    """
    return {
        "name": name("rider-app"),
        "language": language("rider-app"),
        "category": "UTILITY",
        "components": [
            {
                "type": "BODY",
                "text": (
                    "Hi {{1}}, {{2}} has added you as a delivery rider on NOKVO.\n\n"
                    "Install the NOKVO Rider app to get your deliveries and to "
                    "share your location while you ride, so the customer can see "
                    "you on the way."
                ),
                "example": {"body_text": [["Ravi", "Paradise Biryani"]]},
            },
            {
                "type": "FOOTER",
                "text": "Android only. On iPhone, use the delivery link as usual.",
            },
            {
                "type": "BUTTONS",
                "buttons": [
                    {"type": "URL", "text": "Install the app", "url": download_url()}
                ],
            },
        ],
    }


def new_order_template() -> dict:
    """The owner's "an order is waiting" alert.

    ⚠️ THIS IS THE ONLY LAYER THAT REACHES A POCKETED PHONE. The console's
    chime needs the tab open and the screen on; Web Push needs the console
    installed to a home screen on iOS. A WhatsApp message reaches a locked
    phone in a pocket on any handset, which is where a restaurant owner's
    phone actually is.

    ⚠️ AND IT IS A BACKSTOP, NOT A RECEIPT. `app/orders/owner_alert.py` sends
    it only for an order still unaccepted after a grace period — a kitchen
    watching the console accepts in seconds and is never messaged. Alerting on
    every order would cost a conversation each and train an owner to ignore it,
    which is the same failure as an alarm nobody hears.

    Positional: restaurant, order code, total, minutes waiting.
    """
    return {
        "name": name("new-order"),
        "language": language("new-order"),
        "category": "UTILITY",
        "components": [
            {
                "type": "BODY",
                # ⚠️ IT MUST NOT BEGIN WITH A VARIABLE. Meta refuses a body
                # that opens or closes on a placeholder, and says only
                # "Invalid parameter" when it does. The first attempt read
                # "{{1}} — order {{2}} …" and was rejected; the rider's
                # template passed because it opens with "Hi".
                "text": (
                    "Order {{2}} at {{1}} for {{3}} has been waiting {{4}} "
                    "minutes and nobody has accepted it yet.\n\n"
                    "Open the board to accept or reject it."
                ),
                "example": {"body_text": [["Paradise Biryani", "NDW7QK2P1", "₹785", "2"]]},
            },
            {
                "type": "BUTTONS",
                "buttons": [
                    {"type": "URL", "text": "Open orders", "url": console_url()}
                ],
            },
        ],
    }


REGISTRY = {
    "rider-app": rider_app_template,
    "new-order": new_order_template,
}


async def _waba_id(http: httpx.AsyncClient, token: str) -> str:
    """Which WhatsApp Business Account this token administers."""
    if settings.platform_waba_id:
        return settings.platform_waba_id

    # ⚠️ `debug_token` WANTS AN *APP* ACCESS TOKEN, NOT THE TOKEN BEING
    # INSPECTED. Passing the system-user token as both `input_token` and
    # `access_token` returns a bare 400 — which is what the first run of this
    # did, and the message said nothing about why. `{app_id}|{app_secret}` is
    # the documented app token form and needs no extra credential: both halves
    # are already in the environment for the webhook signature check.
    if settings.whatsapp_app_id and settings.whatsapp_app_secret:
        inspector = f"{settings.whatsapp_app_id}|{settings.whatsapp_app_secret}"
    else:
        inspector = token

    response = await http.get(
        f"{GRAPH}/debug_token",
        params={"input_token": token, "access_token": inspector},
    )
    if response.status_code != 200:
        # The body carries Meta's own explanation and no credential — the
        # request did, but that is not echoed back. Printing it is the
        # difference between "HTTP 400" and a fault somebody can act on.
        detail = ""
        try:
            detail = (response.json().get("error") or {}).get("message", "")
        except Exception:  # noqa: BLE001
            detail = response.text[:200]
        raise SystemExit(
            f"could not inspect the platform token: HTTP {response.status_code}"
            f"{': ' + detail if detail else ''}\n"
            "Set PLATFORM_WABA_ID explicitly to skip this discovery."
        )
    scopes = (response.json().get("data") or {}).get("granular_scopes") or []
    for scope in scopes:
        if scope.get("scope") in (
            "whatsapp_business_messaging",
            "whatsapp_business_management",
        ):
            targets = scope.get("target_ids") or []
            if targets:
                return str(targets[0])
    raise SystemExit(
        "the platform token names no WhatsApp Business Account. Set "
        "PLATFORM_WABA_ID explicitly."
    )


async def _whoami(http: httpx.AsyncClient, token: str) -> int:
    """What the platform token actually is, and which WABAs it can reach.

    ⚠️ WRITTEN BECAUSE DISCOVERY FAILED TWICE AND SAID ALMOST NOTHING. The first
    attempt passed the wrong access token and got a bare 400; the second got a
    clean answer whose `granular_scopes` named no WhatsApp Business Account at
    all. Guessing a third time is worse than asking the token to describe
    itself — and the answer is needed exactly once, to fill in
    `PLATFORM_WABA_ID`.

    Read-only, and prints identifiers rather than credentials.
    """
    if settings.whatsapp_app_id and settings.whatsapp_app_secret:
        inspector = f"{settings.whatsapp_app_id}|{settings.whatsapp_app_secret}"
    else:
        inspector = token

    response = await http.get(
        f"{GRAPH}/debug_token",
        params={"input_token": token, "access_token": inspector},
    )
    data = (response.json().get("data") or {}) if response.status_code == 200 else {}
    print(f"debug_token: HTTP {response.status_code}")
    print(f"  type       {data.get('type')}")
    print(f"  app_id     {data.get('app_id')}")
    print(f"  user_id    {data.get('user_id')}")
    print(f"  expires_at {data.get('expires_at')}")
    print(f"  scopes     {', '.join(data.get('scopes') or []) or '(none)'}")
    print("  granular_scopes:")
    for scope in data.get("granular_scopes") or []:
        print(f"    {scope.get('scope')}: {scope.get('target_ids') or '(no targets)'}")

    # The businesses this token acts for, and the WABAs each owns. This is the
    # route that does not depend on granular scopes being populated.
    for path, label in (
        ("me/businesses", "businesses"),
        ("me/accounts", "accounts"),
    ):
        r = await http.get(f"{GRAPH}/{path}", params={"access_token": token})
        print(f"\n{label}: HTTP {r.status_code}")
        if r.status_code != 200:
            print(f"  {(r.json().get('error') or {}).get('message', '')[:160]}")
            continue
        for item in (r.json().get("data") or [])[:10]:
            print(f"  {item.get('id')}  {item.get('name')}")
            if label != "businesses":
                continue
            owned = await http.get(
                f"{GRAPH}/{item.get('id')}/owned_whatsapp_business_accounts",
                params={"access_token": token},
            )
            if owned.status_code == 200:
                for waba in (owned.json().get("data") or []):
                    print(f"    WABA {waba.get('id')}  {waba.get('name')}")
            else:
                msg = (owned.json().get("error") or {}).get("message", "")
                print(f"    (cannot list WABAs: {msg[:120]})")
    return 0


async def _run(action: str, key: str) -> int:
    if action == "show":
        print(json.dumps(REGISTRY[key](), indent=2))
        return 0

    token = settings.platform_access_token
    if not token:
        print("refused: PLATFORM_ACCESS_TOKEN is unset", file=sys.stderr)
        return 2

    async with httpx.AsyncClient(timeout=TIMEOUT) as http:
        if action == "whoami":
            return await _whoami(http, token)

        waba = await _waba_id(http, token)
        print(f"platform WABA: {waba}")

        if action == "whoami":
            return await _whoami(http, token)

        if action == "status":
            response = await http.get(
                f"{GRAPH}/{waba}/message_templates",
                params={"name": name(key), "access_token": token},
            )
            found = (response.json().get("data") or []) if response.status_code == 200 else []
            if not found:
                print(f"  {name(key)}: NOT SUBMITTED")
                return 1
            for item in found:
                print(
                    f"  {item.get('name')}  status={item.get('status')}  "
                    f"category={item.get('category')}  language={item.get('language')}"
                )
                # ⚠️ THE CATEGORY META CHOSE, NOT THE ONE REQUESTED. A template
                # re-categorised to MARKETING costs more and is subject to
                # per-user marketing limits.
                if item.get("category") != "UTILITY":
                    print(
                        f"    note: submitted as UTILITY, Meta made it "
                        f"{item.get('category')}"
                    )
            return 0

        if action == "submit":
            # ⚠️ PROVE IT IS A WABA BEFORE WRITING TO IT. `PLATFORM_WABA_ID` is
            # typed in by a human from a dashboard that shows the phone number
            # id one line above it — the two are the same shape and the wrong
            # one was supplied first time. Listing templates is the same
            # permission the POST needs and touches nothing, so a wrong id
            # fails here, read-only, instead of posting a template at whatever
            # object it happens to name.
            check = await http.get(
                f"{GRAPH}/{waba}/message_templates",
                params={"limit": 1, "access_token": token},
            )
            if check.status_code != 200:
                message = ""
                try:
                    message = (check.json().get("error") or {}).get("message", "")
                except Exception:  # noqa: BLE001
                    message = check.text[:200]
                print(
                    f"refused: {waba} does not answer as a WhatsApp Business "
                    f"Account ({check.status_code}: {message}).\n"
                    "Nothing was created. Check PLATFORM_WABA_ID — the phone "
                    "number id sits one line above it on the dashboard.",
                    file=sys.stderr,
                )
                return 1
            print(f"  verified {waba} answers as a WABA; submitting")

            response = await http.post(
                f"{GRAPH}/{waba}/message_templates",
                params={"access_token": token},
                json=REGISTRY[key](),
            )
            body = response.json()
            if response.status_code >= 400:
                # ⚠️ 2388023 IS "ALREADY EXISTS" AND IS NOT A FAILURE. Re-running
                # this after a rename or a copy-paste should report the template
                # rather than refuse, exactly as `marketing/provision.py` does.
                code = ((body.get("error") or {}).get("error_subcode")
                        or (body.get("error") or {}).get("code"))
                message = (body.get("error") or {}).get("message", "")
                if "already exists" in message.lower() or code == 2388023:
                    print(f"  {name(key)} already exists — nothing to do")
                    return 0
                # ⚠️ `message` ALONE IS USELESS — IT SAYS "Invalid parameter".
                # Meta puts the actionable reason in `error_user_title` and
                # `error_user_msg`, which is where "templates cannot begin with
                # a variable" actually appears. Printing only the generic field
                # cost a round trip that said nothing.
                error = body.get("error") or {}
                detail = " / ".join(
                    part for part in (
                        error.get("error_user_title"),
                        error.get("error_user_msg"),
                        error.get("error_subcode") and f"subcode {error['error_subcode']}",
                    ) if part
                )
                print(
                    f"refused: HTTP {response.status_code}: {message}"
                    f"{chr(10) + '         ' + detail if detail else ''}",
                    file=sys.stderr,
                )
                return 1
            print(f"  submitted {name(key)}: id={body.get('id')} status={body.get('status')}")
            print("  Meta reviews this; `status` reads it back.")
            return 0

    print(f"unknown action: {action}", file=sys.stderr)
    return 2


def main(argv: list[str]) -> int:
    action = argv[1] if len(argv) > 1 else "show"
    key = argv[2] if len(argv) > 2 else "rider-app"
    if action not in ("show", "submit", "status", "whoami"):
        print(__doc__)
        return 2
    if action != "whoami" and key not in REGISTRY:
        print(
            f"unknown template '{key}'. Known: {', '.join(sorted(REGISTRY))}",
            file=sys.stderr,
        )
        return 2
    return asyncio.run(_run(action, key))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
