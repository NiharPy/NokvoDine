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
ALLOWED = {".env.example", ".env.development.example", ".env.production.example"}


def test_no_env_file_with_values_is_tracked():
    tracked = {p for p in _tracked() if ".env" in Path(p).name}

    assert tracked <= ALLOWED, f"a secret-bearing env file is tracked: {tracked - ALLOWED}"


def test_env_bak_specifically_is_gone():
    """Named, because it is the one that actually leaked."""
    assert ".env.bak" not in _tracked()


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

    SAFE = {"ENVIRONMENT", "LOG_LEVEL", "DEBUG", "SENTRY_ENVIRONMENT",
            "SPACES_REGION", "COOKIE_SECURE", "CORS_ORIGINS",
            "DEV_ALLOWED_RECIPIENTS", "WHATSAPP_VERIFY_TOKEN",
            "DATABASE_URL", "PUBLIC_BASE_URL", "SECRET_KEY", "DINER_API_KEY",
            # README §76. A domain list, the same shape as CORS_ORIGINS above
            # and equally not a secret — NOKVO's own domain, not a credential.
            "STAFF_EMAIL_DOMAINS"}

    for line in path.read_text().splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key.strip() in SAFE:
            continue
        assert not value.strip(), f"{template}: {key} carries a value"
