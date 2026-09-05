"""Development and production read different files, and nothing blurs that.

⚠️ WHAT THESE PIN IS A SET OF FILENAMES, WHICH IS AN ODD THING TO TEST UNTIL YOU
NOTICE THAT EVERY FAILURE IN THIS AREA IS SILENT. A wrong filename does not
raise: pydantic tolerates a missing `env_file`, and Docker Compose interpolates
an absent variable to the empty string. So the symptoms are a laptop that boots
with defaults it should not have, or a Caddy asking for a certificate for the
empty domain — neither of which points at the name that caused it.

The split, in one place:

    dev branch   backend/.env.dev        `app/core/config.py`, relative to cwd
    main branch  /opt/nokvo/.env.prod    `env_file:` AND `--env-file`, on the droplet
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2].parent

PROD_ENV = "/opt/nokvo/.env.prod"


def test_settings_read_the_development_file_by_default():
    """⚠️ NOT `.env`. The old name is the one that gets copied between machines —
    it is how `.env.bak` came to hold a live token — and a file called `.env.dev`
    with a production `DATABASE_URL` in it reads as wrong at a glance."""
    from app.core.config import _ENV_FILE

    assert _ENV_FILE == ".env.dev"


def test_the_operational_sites_use_the_new_path():
    """⚠️ ASSERTED AS A POSITIVE, NOT AS THE ABSENCE OF THE OLD STRING. The
    migration guards in `scripts/pull-secrets.py`, `scripts/deploy.sh` and
    `.github/workflows/deploy.yml` all name `/opt/nokvo/.env` ON PURPOSE — they
    exist to tell an operator which file to move. A test that banned the old
    name outright would fail on exactly the code written to handle the rename,
    so this checks the lines that ACT instead.
    """
    checks = {
        ".github/workflows/deploy.yml": [
            f"python3 scripts/pull-secrets.py {PROD_ENV}",
            f"docker compose --env-file {PROD_ENV}",
        ],
        "scripts/deploy.sh": [
            f"ENV_PROD={PROD_ENV}",
            'COMPOSE="docker compose --env-file $ENV_PROD',
        ],
    }
    for relative, expected in checks.items():
        text = (ROOT / relative).read_text(encoding="utf-8")
        for fragment in expected:
            assert fragment in text, f"{relative}: expected {fragment!r}"


@pytest.mark.parametrize(
    "invocation",
    [
        # Every compose call must name the env file, because compose only
        # auto-loads one called literally `.env` from the project directory.
        ".github/workflows/deploy.yml",
        "scripts/deploy.sh",
    ],
)
def test_every_compose_call_names_the_env_file(invocation):
    """⚠️ THE FAILURE A MISSED `--env-file` PRODUCES IS A GREEN DEPLOY. Only
    `GRAFANA_ADMIN_PASSWORD` is written `${...:?}`; `DOMAIN` and
    `NEXT_PUBLIC_IMAGE_HOST` interpolate to empty and the stack comes up wrong
    rather than not at all."""
    text = (ROOT / invocation).read_text(encoding="utf-8")

    bare = [
        line.strip()
        for line in text.splitlines()
        if "docker compose" in line
        and "--env-file" not in line
        and "$COMPOSE" not in line
        and not line.strip().startswith("#")
    ]
    assert not bare, f"{invocation}: compose called without --env-file:\n" + "\n".join(bare)


def test_the_compose_file_reads_the_production_env_file():
    text = (ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert f"env_file: [{PROD_ENV}]" in text
