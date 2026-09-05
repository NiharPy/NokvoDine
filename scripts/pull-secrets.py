#!/usr/bin/env python3
"""Write Key Vault secrets into an env file, at deploy time.

    scripts/pull-secrets.py <path-to-env-file> [--map infra/secrets.map] [--dry-run] [--create]

⚠️ THE VAULT WAS WRITE-ONLY UNTIL THIS EXISTED. `infra/provision-test.sh` puts
secrets in with `az keyvault secret set`, and nothing ever read them back —
every "pull this from Key Vault" comment in `app/core/config.py` meant a human
opening a terminal and copying a value into a file by hand. That is what made
`/opt/nokvo/.env.prod` a thing edited on a droplet at 1am. See README §90.

⚠️ DEPLOY TIME, NOT BOOT TIME, AND THAT IS THE WHOLE DESIGN. Fetching at
container start would mean the product cannot take orders when Key Vault is
unreachable — the app runs on a DigitalOcean droplet in `blr1` and the vault is
Azure `centralindia`, so every boot would depend on a cross-cloud egress path
that today it does not need. Here a fetch failure fails the DEPLOY, which is a
person watching a log, and the running containers keep serving with the values
they already have.

⚠️ STDLIB ONLY, BECAUSE IT RUNS ON THE HOST RATHER THAN IN A CONTAINER. The
self-hosted runner is the droplet; `pip install` there would put deploy tooling
into whatever Python the box happens to have. `az` is not assumed either — this
is the REST API and `urllib`.

⚠️ IT NEVER PRINTS A SECRET. Not on success, not in an error, not in `--dry-run`.
The output of this script is a GitHub Actions log.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

#: Azure's OAuth2 endpoint and the audience for Key Vault data-plane calls.
LOGIN = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
SCOPE = "https://vault.azure.net/.default"
API_VERSION = "7.4"

TIMEOUT = 20


class Failed(Exception):
    """Anything that should stop the deploy. The message never carries a value."""


def _post_form(url: str, form: dict[str, str]) -> dict:
    body = urllib.parse.urlencode(form).encode()
    request = urllib.request.Request(url, data=body, method="POST")
    request.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        # ⚠️ THE BODY IS NOT INCLUDED. An AAD error echoes the request, and the
        # request carries the client secret.
        raise Failed(f"token request refused: HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        raise Failed(f"could not reach Azure AD: {exc.reason}") from None


def token(tenant: str, client_id: str, client_secret: str) -> str:
    payload = _post_form(
        LOGIN.format(tenant=tenant),
        {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
            "scope": SCOPE,
        },
    )
    access = payload.get("access_token")
    if not access:
        raise Failed("Azure AD returned no access token")
    return access


def secret(vault: str, name: str, access: str) -> str:
    url = f"https://{vault}.vault.azure.net/secrets/{name}?api-version={API_VERSION}"
    request = urllib.request.Request(url)
    request.add_header("Authorization", f"Bearer {access}")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            value = json.load(response).get("value")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise Failed(f"{name!r} is not in the vault") from None
        if exc.code == 403:
            raise Failed(
                f"refused reading {name!r} — the service principal needs the "
                "'Key Vault Secrets User' role on this vault"
            ) from None
        raise Failed(f"reading {name!r} failed: HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        raise Failed(f"could not reach the vault: {exc.reason}") from None

    if value is None:
        raise Failed(f"{name!r} exists but has no value")
    return value


def mapping(path: Path) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) != 2:
            raise Failed(f"{path}: cannot read {line!r} as '<secret> <ENV_VAR>'")
        pairs.append((parts[0], parts[1]))
    if not pairs:
        raise Failed(f"{path}: no mappings")
    return pairs


def merge(target: Path, values: dict[str, str]) -> tuple[int, int]:
    """Rewrite the mapped keys in place, leaving every other line alone.

    ⚠️ REWRITTEN IN PLACE, NOT APPENDED, the rule `scripts/set-spaces.sh` and
    `scripts/set-smtp.sh` both state: two `DATABASE_URL=` lines leave which one
    wins depending on how the file is read, which shows up as "the credentials
    are wrong" with both values looking correct.

    ⚠️ AND WRITTEN ATOMICALLY, AFTER EVERY FETCH HAS SUCCEEDED. A partial write
    here is a production env file with half its secrets — worse than not running
    at all, and it happens exactly when the network is already misbehaving.
    """
    existing = target.read_text(encoding="utf-8").splitlines() if target.exists() else []
    wanted = set(values)

    kept = [
        line
        for line in existing
        if not (
            "=" in line
            and not line.lstrip().startswith("#")
            and line.split("=", 1)[0].strip() in wanted
        )
    ]
    replaced = len(existing) - len(kept)

    while kept and not kept[-1].strip():
        kept.pop()

    body = kept + ["", "# --- from Key Vault, written by scripts/pull-secrets.py ---"]
    body += [f"{key}={values[key]}" for key in sorted(values)]

    temporary = target.with_suffix(target.suffix + ".new")
    old_mask = os.umask(0o077)
    try:
        temporary.write_text("\n".join(body) + "\n", encoding="utf-8")
        temporary.replace(target)
    finally:
        os.umask(old_mask)
    target.chmod(0o600)

    return replaced, len(values) - replaced


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, help="env file to write")
    parser.add_argument("--map", type=Path, default=Path("infra/secrets.map"))
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="fetch and report, write nothing",
    )
    parser.add_argument(
        "--create",
        action="store_true",
        help="allow writing a target that does not exist yet (first provision only)",
    )
    args = parser.parse_args()

    missing = [
        name
        for name in ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET", "AZURE_KEY_VAULT")
        if not os.environ.get(name)
    ]
    if missing:
        print(f"refused: {', '.join(missing)} not set in the environment", file=sys.stderr)
        print("  see infra/README-secrets.md for creating the service principal", file=sys.stderr)
        return 2

    vault = os.environ["AZURE_KEY_VAULT"]

    # ⚠️ A MISSING TARGET IS AN EMERGENCY, NOT A BLANK SLATE, AND THIS GUARD IS
    # THE WHOLE REASON THE `/opt/nokvo/.env` -> `/opt/nokvo/.env.prod` RENAME IS
    # SURVIVABLE. `merge` treats a non-existent file as no existing lines and
    # writes only what the vault returned. `infra/secrets.map` holds FOUR
    # entries; the droplet's env file holds dozens. So pointing this script at a
    # path that does not exist yet produces a valid-looking 4-line env file, and
    # the deploy that follows starts containers with no DOMAIN, no WhatsApp
    # credentials and no SMTP — an outage whose cause is a filename.
    #
    # Refusing costs a `mv` on the droplet, once. See infra/README-secrets.md.
    if not args.dry_run and not args.create and not args.target.exists():
        print(f"refused: {args.target} does not exist", file=sys.stderr)
        print(
            "  This script REWRITES the mapped keys of an existing env file; it "
            "does not\n  build one. Writing a fresh file here would drop every "
            "value that is not\n  in infra/secrets.map — which is most of them.",
            file=sys.stderr,
        )
        print(
            "\n  If this is the rename from /opt/nokvo/.env, move it first:\n"
            "      mv /opt/nokvo/.env /opt/nokvo/.env.prod\n"
            "  If this really is a first provision, pass --create.",
            file=sys.stderr,
        )
        return 2

    try:
        pairs = mapping(args.map)
        access = token(
            os.environ["AZURE_TENANT_ID"],
            os.environ["AZURE_CLIENT_ID"],
            os.environ["AZURE_CLIENT_SECRET"],
        )
        # ⚠️ EVERY ONE FETCHED BEFORE ANYTHING IS WRITTEN. See `merge`.
        values = {env: secret(vault, name, access) for name, env in pairs}
    except Failed as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1

    print(f"read {len(values)} secrets from {vault}: {', '.join(sorted(values))}")

    if args.dry_run:
        print(f"dry run — {args.target} not written")
        return 0

    replaced, added = merge(args.target, values)
    print(f"wrote {args.target} ({replaced} replaced, {added} added)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
