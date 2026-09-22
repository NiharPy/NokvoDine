"""The two links the bot hands out, and the credential inside one of them.

⚠️ THE HISTORY LINK IS A BEARER CREDENTIAL TO EVERY ORDER A PHONE NUMBER HAS
EVER PLACED, ACROSS EVERY RESTAURANT. That is a materially wider disclosure than
`/t/<token>`, which opens exactly one order, and it deserves a different
mechanism rather than the same one stretched.

⚠️ SIGNED, NOT STORED, WHICH INVERTS `app/self_delivery/tokens.py`'s RULE ON
PURPOSE. That module stores an HMAC of a random token so "a leaked backup is
not also a leaked delivery". Here there is no parent row to hang a hash on and
no table worth creating for one — so the token carries its own proof instead:
a signature over the `wa_id` and an expiry, verifiable with `SECRET_KEY` and
nothing else. There is no row to leak at all, which is strictly better for the
same reason that rule exists.

What it gives up is per-link revocation, and a short life is what stands in for
that: `platform_history_ttl_minutes`, an hour by default. A diner reads the page
and moves on; one who comes back taps the button again.

⚠️ `SECRET_KEY` MUST BE SET IN THE ENVIRONMENT — the warning
`app/self_delivery/tokens.py` opens with, and it bites harder here. With
`secret_key_is_ephemeral` a token signed by one worker verifies nowhere else and
dies on restart, and a wrong key is indistinguishable from a forged token.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt

from app.core.config import settings

#: What the token is FOR. Checked on the way in, so a session cookie from
#: `app/core/security.py` — signed with the same key — can never be presented
#: as an order-history link, or the reverse. Two credentials that share a
#: signing key and not a purpose claim are one bug away from being the same
#: credential.
AUDIENCE = "nokvo:order-history"


def mint_history_token(wa_id: str, *, now: datetime | None = None) -> str:
    """A fresh, short-lived, single-purpose link credential for this diner."""
    issued = now or datetime.now(UTC)
    return jwt.encode(
        {
            "sub": wa_id,
            "aud": AUDIENCE,
            "iat": issued,
            "exp": issued
            + timedelta(minutes=settings.platform_history_ttl_minutes),
        },
        settings.secret_key,
        algorithm=settings.jwt_algorithm,
    )


def read_history_token(token: str) -> str | None:
    """The `wa_id` this token opens, or None if it is bad, forged or expired.

    One return for every failure. A caller that could tell "expired" from
    "forged" would be a way to probe the signing key, and the page says the
    same helpful thing either way: ask the bot for a new link.
    """
    try:
        payload = jwt.decode(
            token,
            settings.secret_key,
            algorithms=[settings.jwt_algorithm],
            audience=AUDIENCE,
        )
        wa_id = payload["sub"]
        return str(wa_id) if wa_id else None
    except (jwt.InvalidTokenError, KeyError, TypeError, ValueError):
        return None


def history_url(wa_id: str) -> str:
    """`{PUBLIC_BASE_URL}/h/<token>` — the shape `/r/` and `/t/` already use."""
    return (
        f"{settings.public_base_url.rstrip('/')}/h/{mint_history_token(wa_id)}"
    )


def discover_url() -> str:
    """`{PUBLIC_BASE_URL}/dine` — no token, nothing personal, shareable."""
    return f"{settings.public_base_url.rstrip('/')}/dine"


def signup_url() -> str:
    """Where a restaurant owner goes to list their kitchen.

    `{PUBLIC_BASE_URL}/` — the `(kitchens)` route group, which its own layout
    notes is what makes `/` the page that asks a restaurant to join. No token:
    this is a public marketing page and the form behind it is `/api/join`,
    which `app/api/partners.py` keeps unauthenticated on purpose — "an account
    they do not have is the thing they are applying for".

    Added for `app/platform_bot/handler.py`'s owner branch. Until 2026-09-22 a
    restaurant owner who messaged the platform number was answered with "what
    are you hungry for?", which README §1 makes the expensive kind of wrong:
    onboarding throughput is not the constraint on the Hyderabad plan, sales
    is, and this number is where inbound sales lands.
    """
    return f"{settings.public_base_url.rstrip('/')}/"
