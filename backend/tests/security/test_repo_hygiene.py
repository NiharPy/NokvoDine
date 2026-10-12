"""Secrets must not be in the repository.

⚠️ THIS IS A TEST BECAUSE IT ALREADY HAPPENED ONCE. `.env.bak` was committed on
2026-08-18 carrying a WhatsApp access token, a WABA id and a personal phone
number — while its own first line claimed it was gitignored. It was still
tracked on 2026-09-02, four days and sixty README sections later, because
nothing looked.

⚠️ AND IT MATTERS MORE NOW THAN IT DID THEN: CI has repository access, so
anything tracked here is reachable by every workflow run.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2].parent


def _tracked() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    return out.stdout.splitlines()


#: The only env files that may ever be tracked. Every value in them is blank,
#: which is the property that makes them safe — see `.gitignore`.
#:
#: ⚠️ `.env.dev` AND `.env.prod` ARE NOT HERE AND MUST NEVER BE. They are the
#: real files — a developer's machine and /opt/nokvo/.env.prod on the droplet.
#: Only the `.example` templates are tracked.
ALLOWED = {".env.example", ".env.dev.example", ".env.prod.example"}


def test_no_env_file_with_values_is_tracked():
    tracked = {p for p in _tracked() if ".env" in Path(p).name}

    assert tracked <= ALLOWED, f"a secret-bearing env file is tracked: {tracked - ALLOWED}"


def test_env_bak_specifically_is_gone():
    """Named, because it is the one that actually leaked."""
    assert ".env.bak" not in _tracked()


#: Names whose value is configuration rather than a credential, so a template
#: may ship one filled in. Keyed by template, because the same NAME is safe in
#: one and dangerous in the other.
#:
#: ⚠️ `SECRET_KEY` IS THE REASON THIS IS PER-TEMPLATE RATHER THAN ONE SET.
#: It was globally allowed so that `.env.dev.example` could carry the obvious
#: `dev-only-not-a-real-key-0000000000000000` — and that exemption is exactly
#: what let a REAL `openssl rand -hex 32` value sit in the production template
#: from commit ad8f0b7 until it was found by reading the file. The key that
#: signs sessions, rider links, tracking links and order-history links was in
#: the repository, and the test written to prevent that was allowing it by
#: name. A blanket allowlist is a hole shaped like whatever is on it.
CONFIG_NOT_CREDENTIAL = {
    "ENVIRONMENT", "LOG_LEVEL", "DEBUG", "SENTRY_ENVIRONMENT",
    "SPACES_REGION", "COOKIE_SECURE", "CORS_ORIGINS",
    "DEV_ALLOWED_RECIPIENTS", "PUBLIC_BASE_URL",
    # README §76. A domain list, the same shape as CORS_ORIGINS above
    # and equally not a secret — NOKVO's own domain, not a credential.
    "STAFF_EMAIL_DOMAINS",
    # README §124, renamed in §131. Names a MODE, not a secret: `sandbox` or
    # `production`, the same category as ENVIRONMENT above. It is on this list
    # precisely so the templates can ship it FILLED IN — `.env.dev.example`
    # carries `sandbox` and `.env.prod.example` carries `production`, which is
    # the one place a reader is told which way round it goes before they copy
    # the file. Leaving it blank would make the safest value invisible.
    #
    # ⚠️ AND IT IS SAFE TO SHIP EITHER WAY, WHICH IS WHY IT QUALIFIES. Both
    # wrong combinations are refused at boot by `app/core/deployment.py`, so a
    # template value cannot become a running misconfiguration the way a
    # credential can.
    "CASHFREE_MODE",
    # README §140. The payout side of the same argument, and it qualifies for
    # the same reason and ONLY because that reason is now true: both wrong
    # combinations are refused at boot — a laptop holding production payout
    # credentials, and a production deployment pointed at the sandbox host —
    # see `app/core/deployment.py` and `tests/deployment/test_payout_safety.py`.
    #
    # ⚠️ UNTIL THOSE GUARDS EXISTED THIS WOULD NOT HAVE BELONGED HERE, which is
    # the whole test the allowlist is applying: a mode is safe to ship in a
    # template exactly when it cannot become a running misconfiguration.
    "CASHFREE_PAYOUT_MODE",
    # ⚠️ AND THESE TWO MUST SHIP FILLED IN, for the reason stated below about
    # booleans: pydantic parses `PAYOUTS_ENABLED=` as the empty string and
    # raises, so a blank is not a cautious default — it is a deployment that
    # does not boot. `false` and `0` are also the safe values, which is the
    # combination that makes them right to ship.
    "PAYOUTS_ENABLED", "PAYOUT_MINIMUM_PAISE",
    # README §132. Not a credential — it names WHO allocates the restaurant's
    # share, and it must ship filled in for the same boolean reason: blank is a
    # boot failure, and `false` is both the safe value and the true one until
    # Cashfree enables Easy Split on the merchant account.
    "DINER_PAYMENTS_SPLIT_ENABLED",
    # README §125. Configuration in the same sense as DEBUG above: switches and
    # a Deepgram LANGUAGE (`multi` or `te`). None is a credential —
    # `DEEPGRAM_API_KEY` is, and is deliberately NOT on this list.
    #
    # ⚠️ "FOUR NAMES ... AND A LIST OF RESTAURANT IDS" UNTIL §227. The list was
    # `ORDERING_PILOT_RESTAURANT_IDS`, the tenant cohort that is now deleted;
    # the count moved with it. A comment naming a membership it no longer has is
    # how this file's own subject — a stale template — gets into the tests
    # guarding against stale templates.
    #
    # ⚠️ AND A BLANK BOOLEAN IS NOT A SAFE DEFAULT, IT IS A BOOT FAILURE.
    # pydantic parses `INBOUND_QUEUE_ENABLED=` as the empty string and raises
    # `bool_parsing`, so a template that shipped these blank would hand somebody
    # a file that refuses to start. Shipping `false` is what makes "off unless
    # you turn it on" both true and visible — the same argument PAYU_MODE is
    # here on.
    "INBOUND_QUEUE_ENABLED", "VOICE_ORDERING_ENABLED",
    # §132: an opt-in feature switch, not a credential. Templates keep it off.
    "DINER_PAYMENTS_ENABLED",
    "DEEPGRAM_LANGUAGE",
    # §229. Whether provisioning publishes the flow it just created. Not a
    # credential, and here for the blank-boolean reason above: pydantic parses
    # `FLOWS_AUTOPUBLISH=` as the empty string and raises `bool_parsing`, so a
    # template shipping it blank would hand somebody a file that refuses to
    # start. It ships `true`, which is both the intended value and the visible
    # one — a restaurant onboarded with it unset would go live with seven
    # DRAFT flows and need an engineer.
    "FLOWS_AUTOPUBLISH",
    # README §157. A hostname on a private compose network, and it carries no
    # secret to carry: the redis service has no password and no published port
    # — `docker-compose.prod.yml` argues at length that the absence of `ports:`
    # IS the security control, because an exposed Redis with no password is
    # among the most reliably exploited services on the internet. Anyone who
    # can read `redis://redis:6379/0` can already read the compose file that
    # names the service.
    #
    # ⚠️ AND IT MUST SHIP FILLED IN, WHICH IS THE WHOLE REASON IT IS HERE. A
    # blank `REDIS_URL` is not a cautious default: both of its users fail open
    # and log nothing, so an unset value silently drops every rate limit back to
    # per-worker counters (doubled across the two workers, reset on every
    # deploy) and leaves `app/platform_bot/memory.py` holding nothing. Shipping
    # the real value is what makes "on unless you remove it" both true and
    # visible — the same argument the booleans above are here on, reached from
    # the opposite direction.
    "REDIS_URL",
}

#: What each template may carry ON TOP of the shared set above.
EXTRA = {
    # ⚠️ THE DEVELOPMENT TEMPLATE MAY SHIP WORKING VALUES, AND SHOULD. They are
    # a localhost database, a key that says it is not a key, and a webhook
    # string Meta echoes back — none of them opens anything. A dev template
    # nobody can run is a dev template nobody uses.
    ".env.dev.example": {"DATABASE_URL", "SECRET_KEY", "DINER_API_KEY",
                         "WHATSAPP_VERIFY_TOKEN"},
    # ⚠️ AND THE PRODUCTION TEMPLATE MAY SHIP NONE. Every name above is a live
    # credential here. This empty set is the point of the whole file.
    ".env.prod.example": set(),
}


@pytest.mark.parametrize(
    "template", sorted(ALLOWED - {".env.example"})
)
def test_the_tracked_templates_hold_no_values(template):
    """⚠️ THE PROPERTY THAT MAKES THE `.gitignore` NEGATIONS SAFE. They are
    exempted from `.env.*` only because they are blank; a filled-in one would
    make the exemption a hole."""
    path = ROOT / template
    if not path.exists():
        pytest.skip(f"{template} not present")

    SAFE = CONFIG_NOT_CREDENTIAL | EXTRA[template]

    for line in path.read_text().splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key.strip() in SAFE:
            continue
        assert not value.strip(), f"{template}: {key} carries a value"
