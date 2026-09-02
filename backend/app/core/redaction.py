"""What must never leave this process in a log line.

⚠️ THIS EXISTS BECAUSE LOGS NOW GO SOMEWHERE. Until now they went to a terminal
and died there, and 85 call sites were written on that assumption. They are
about to be shipped to Loki, indexed, retained and searched — and this codebase
has already written down the rule that makes that dangerous.
`app/api/history.py`:

    "The token is never echoed back, not in a response and not in a log.
     `wa_id` is not logged either: a phone number in a log file is the personal
     data this route exists to protect."

That rule was enforced by hand, one call site at a time. Shipping logs off the
box turns "somebody remembered" into a bad bet across 85 sites and everything
written after today. So it moves into the pipeline, where forgetting is not
possible.

WHAT IS REDACTED, AND WHY EACH ONE

    phone numbers      a diner's identity on this platform IS their number
    delivery addresses where somebody lives
    tokens             `/h/`, `/r/` and `/t/` links are bearer credentials, and
                       a link in a log file is an unauthenticated door
    GSTINs             a supplier's tax registration
    API keys           anything key-shaped, because the alternative is finding
                       out which ones were key-shaped after they are indexed

⚠️ REDACTION IS NOT DELETION — IT IS A STABLE HASH. `phone=<redacted>` makes a
log useless for the thing logs are for: following one diner through a failing
order. `phone=ph_9f2a1c` is followable, correlatable across lines, and reveals
nothing. The salt is `SECRET_KEY`, so two deployments produce different digests
for the same number and a leaked log cannot be rainbow-tabled back.

⚠️ IT SCANS VALUES, NOT ONLY KEY NAMES. Redacting a field called `wa_id` and
missing the same number interpolated into "could not reach 919876500011" would
be the reassuring half of the job. Both run.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from app.core.config import settings

#: Fields whose VALUE is sensitive whatever it looks like. Matched on the key,
#: case-insensitively, as a substring — `diner_wa_id` and `wa_id` both hit.
SENSITIVE_KEYS = (
    "wa_id",
    "phone",
    "msisdn",
    "address",
    "recipient",
    "token",
    "secret",
    "password",
    "api_key",
    "apikey",
    "authorization",
    "credential",
    "gstin",
    "diner_name",
    "email",
)

#: Keys that merely CONTAIN one of the above but are safe, because the value is
#: a count, a flag or an id rather than the thing itself. Without this,
#: `phone_number_id` — Meta's opaque routing id, which every debugging session
#: needs — would be hashed into uselessness.
SAFE_KEYS = frozenset(
    {
        "phone_number_id",
        "token_hash",
        "tokens",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "max_tokens",
        "has_token",
        "address_id",
        "diner_address_id",
    }
)

#: An E.164-ish run of digits. 10 is the shortest Indian mobile without a
#: country code; 15 is E.164's maximum.
_PHONE = re.compile(r"(?<!\d)(\+?\d{10,15})(?!\d)")

#: A GSTIN, by shape. See `app/invoicing/gstin.py`.
_GSTIN = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z][A-Z][0-9A-Z]\b")

#: A JWT, which is what `/h/` links carry.
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")

#: A long opaque run — `secrets.token_urlsafe(32)` for rider and tracking links.
#:
#: ⚠️ IT ALSO CATCHES WhatsApp MESSAGE IDS, AND THAT TURNS OUT TO BE NECESSARY
#: RATHER THAN COLLATERAL. A `wamid` looks opaque but is base64, and decoding one
#: gives the recipient's phone number in plain bytes:
#:
#:     wamid.HBgMOTE5ODc2NTAwMDExFQIAEhgg...
#:     -> b'\x1c\x18\x0c919876500011\x15\x02\x00\x12\x18 ...'
#:
#: So every "processed message" and "dropped message" line the webhook writes
#: was carrying a diner's number in encoded form — which `_PHONE` could never
#: have matched, because there are no digits to match. Confirmed on a live run
#: on 2026-09-01; see README §66.
#:
#: The wamid stays USEFUL after redaction because the fingerprint is stable: the
#: same message hashes to the same `tok_…` every time, so "did this arrive
#: twice" — the only question a wamid is asked in this system — is still
#: answerable from the logs.
_OPAQUE = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{40,}(?![A-Za-z0-9_-])")

#: How much of the digest to keep. Six hex characters is 16.7M buckets — enough
#: that two diners colliding inside one incident is not a practical worry, short
#: enough to read in a log line.
_DIGEST_CHARS = 6

MAX_STRING = 4_000

#: How much of the END of an over-long string survives. A traceback's last
#: frames and its exception line are the diagnosis; the first frames are almost
#: always `starlette/routing.py` and say nothing.
_TAIL_CHARS = 1_200


def fingerprint(value: object, prefix: str = "x") -> str:
    """A stable, salted, non-reversible stand-in.

    Same input always gives the same output within a deployment, so a diner can
    be followed across log lines; different across deployments, so a leaked log
    cannot be replayed against another.
    """
    digest = hashlib.blake2b(
        f"{settings.secret_key}:{value}".encode(), digest_size=8
    ).hexdigest()[:_DIGEST_CHARS]
    return f"{prefix}_{digest}"


def _scrub_text(text: str) -> str:
    """Replace anything sensitive-looking inside a free-form string.

    ⚠️ THE HALF PEOPLE FORGET. Every one of the 85 existing call sites
    interpolates values into a message — "could not reach %s", "order %s at
    restaurant %s" — so key-based redaction alone would ship the same phone
    number in the text of the line it just redacted the field of.
    """
    if len(text) > MAX_STRING:
        # ⚠️ KEEP BOTH ENDS, BECAUSE A TRACEBACK'S ANSWER IS AT THE BOTTOM.
        # Truncating from the tail kept the frames and threw away the exception
        # type and message — which is the only part anyone reads. It cost a
        # diagnosis in §67 and then hid the deployment guard's own refusal
        # message in §69, so it is now head + tail with the middle elided.
        head = text[: MAX_STRING - _TAIL_CHARS]
        text = f"{head}\n… [{len(text) - MAX_STRING} chars elided] …\n{text[-_TAIL_CHARS:]}"
    text = _JWT.sub(lambda m: fingerprint(m.group(0), "tok"), text)
    text = _GSTIN.sub(lambda m: fingerprint(m.group(0), "gst"), text)
    text = _PHONE.sub(lambda m: fingerprint(m.group(0), "ph"), text)
    return _OPAQUE.sub(lambda m: fingerprint(m.group(0), "tok"), text)


def _is_sensitive(key: str) -> bool:
    lowered = key.lower()
    if lowered in SAFE_KEYS:
        return False
    return any(marker in lowered for marker in SENSITIVE_KEYS)


def redact(value: Any, key: str | None = None, _depth: int = 0) -> Any:
    """Scrub one value, recursively. The single entry point.

    Used by the structlog processor AND by Sentry's `before_send`, so the two
    cannot disagree about what is safe to send — one definition, two consumers.
    """
    if _depth > 6:  # pragma: no cover - defensive against cyclic structures
        return "…"

    if key is not None and _is_sensitive(key) and value is not None:
        prefix = "ph" if "phone" in key.lower() or "wa_id" in key.lower() else "red"
        return fingerprint(value, prefix)

    if isinstance(value, str):
        return _scrub_text(value)
    if isinstance(value, dict):
        return {k: redact(v, k, _depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v, key, _depth + 1) for v in value]
    return value
