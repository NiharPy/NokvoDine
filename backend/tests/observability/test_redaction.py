"""What must never leave this process in a log line.

⚠️ THIS IS THE ASSERTION THAT MATTERS IN THE WHOLE OBSERVABILITY CHANGE. Logs
used to go to a terminal and die there. They now go to Loki, where they are
indexed, retained for a fortnight and searchable — so the rule
`app/api/history.py` states, that a phone number in a log file is the personal
data the route exists to protect, stops being something 85 call sites remember
individually and has to be enforced by the pipeline.
"""

from __future__ import annotations

import json
import logging

import pytest

from app.core.logging import configure_logging
from app.core.redaction import fingerprint, redact

PHONE = "919876500011"
GSTIN = "36AAPFU0939F1ZW"
JWT = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
    ".eyJzdWIiOiI5MTk4NzY1MDAwMTEiLCJhdWQiOiJub2t2byJ9"
    ".Ykq03dnFeuD81FHQyWHAFbGLHLIE9JZ4TZGocl2RIYo"
)
RIDER_TOKEN = "Xb3kQ9wLp2ZrT7yVn4Ms8Hc1Jd6Fg0Ae5Bu2Ct9Ky4Nx"


@pytest.fixture
def emitted():
    """Configure JSON logging into a buffer, and return a reader for it.

    A buffer rather than real stdout because pytest installs its own logging
    capture and swaps `sys.stdout` — reading that would assert against pytest's
    plumbing instead of this pipeline. Every processor, the formatter and the
    renderer all run.
    """
    import io

    buffer = io.StringIO()
    configure_logging(force_json=True, stream=buffer)

    def read() -> list[dict]:
        lines = buffer.getvalue().strip().splitlines()
        return [json.loads(line) for line in lines if line.startswith("{")]

    yield read
    # Leave the root logger as the rest of the suite expects to find it.
    logging.getLogger().handlers = []


# ------------------------------------------------------ the pipeline itself


def test_a_phone_number_does_not_survive_the_pipeline(emitted):
    """⚠️ THE ONE. A diner's number is their identity on this platform."""
    logging.getLogger("nokvo.test").warning(
        "could not reach %s for order %s", PHONE, "ND2WANCQ9"
    )

    (line,) = emitted()
    assert PHONE not in json.dumps(line)
    # And the line is still useful: the order code is untouched, so somebody
    # debugging can still find the order.
    assert "ND2WANCQ9" in line["event"]


def test_a_structured_field_is_redacted_too(emitted):
    from app.core.logging import get_logger

    get_logger("nokvo.test").info(
        "order placed", diner_wa_id=PHONE, restaurant_id=7
    )

    (line,) = emitted()
    assert PHONE not in json.dumps(line)
    assert line["restaurant_id"] == 7


def test_an_exception_message_is_redacted(emitted):
    """⚠️ THE ONE MOST LIKELY TO BE MISSED. `exc_info` arrives as live objects,
    not a string, so a redactor that ran before the traceback was formatted
    would walk straight past the number inside it — in exactly the kind of line
    somebody pastes into a chat."""
    try:
        raise ValueError(f"could not reach {PHONE}")
    except ValueError:
        logging.getLogger("nokvo.test").exception("tick failed")

    (line,) = emitted()
    assert PHONE not in json.dumps(line)
    assert "ValueError" in line["exception"]


#: ⚠️ A WhatsApp MESSAGE ID, WHICH BASE64-ENCODES THE DINER'S PHONE NUMBER.
#: `wamid.HBgMOTE5ODc2NTAwMDEx...` decodes to bytes containing `919876500011`
#: verbatim — so every "processed" and "dropped message" line the webhook writes
#: carries a number that NO phone-number regex could ever match, because in that
#: form there are no digits to match. Found on a live tunnel run, 2026-09-01.
WAMID = (
    "wamid.HBgMOTE5ODc2NTAwMDExFQIAEhggN0JCNDU2Nzg5QUJDREVGMDEyMzQ1Njc4OUFCQ0RFRg=="
)


def test_a_wamid_does_not_leak_the_number_it_encodes():
    """The case that motivates redacting opaque runs at all."""
    import base64

    body = WAMID.split(".", 1)[1]
    decoded = base64.b64decode(body + "=" * (-len(body) % 4))
    assert b"919876500011" in decoded, "the premise: a wamid embeds the number"

    assert PHONE not in redact(f"processed {WAMID}")


def test_a_redacted_wamid_is_still_correlatable():
    """⚠️ AND IT MUST STAY USEFUL. "Did this message arrive twice" is the only
    question a wamid is ever asked here, and a stable fingerprint still answers
    it — deduplication debugging survives the redaction."""
    once = redact(f"processed {WAMID}")
    twice = redact(f"dropped {WAMID}")

    token = once.split("wamid.")[1]
    assert token in twice, "the same message must hash the same way"


@pytest.mark.parametrize(
    "secret",
    [PHONE, GSTIN, JWT, RIDER_TOKEN, WAMID],
    ids=["phone", "gstin", "jwt", "token", "wamid"],
)
def test_nothing_sensitive_survives_free_text(emitted, secret):
    logging.getLogger("nokvo.test").info("saw %s in the wild", secret)

    (line,) = emitted()
    assert secret not in json.dumps(line)


# ------------------------------------------------------- what must survive


def test_the_line_stays_useful():
    """⚠️ REDACTION IS A STABLE HASH, NOT DELETION. `<redacted>` would make a
    log useless for the thing logs are for — following one diner through one
    failing order."""
    first = redact({"diner_wa_id": PHONE})
    second = redact({"diner_wa_id": PHONE})

    assert first == second, "the same diner must be followable across lines"
    assert first["diner_wa_id"] != redact({"diner_wa_id": "919876500012"})[
        "diner_wa_id"
    ]


@pytest.mark.parametrize(
    "key, value",
    [
        ("phone_number_id", "1342343178954784"),
        ("restaurant_id", 3),
        ("prompt_tokens", 412),
        ("code", "ND2WANCQ9"),
        ("token_hash", "abc123"),
        ("status", "completed"),
    ],
)
def test_operational_fields_are_not_hashed(key, value):
    """⚠️ OVER-REDACTING IS ITS OWN FAILURE. `phone_number_id` is Meta's opaque
    routing id and every debugging session needs it; hashing it because the key
    contains "phone" would make the logs unusable in the exact incident they
    were collected for."""
    assert redact({key: value})[key] == value


def test_the_salt_is_the_secret_key(monkeypatch):
    """Two deployments produce different digests for the same number, so a
    leaked log cannot be replayed against another environment."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "secret_key", "one")
    first = fingerprint(PHONE)
    monkeypatch.setattr(settings, "secret_key", "two")

    assert fingerprint(PHONE) != first


def test_nested_structures_are_reached():
    payload = {"order": {"lines": [{"delivery_address_text": "12 Road No 1"}]}}

    assert "12 Road No 1" not in json.dumps(redact(payload))
