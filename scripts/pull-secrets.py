#!/usr/bin/env python3
"""Load production secrets, optionally publishing new variables first.

With --sync-new, every variable in the target file is managed automatically.
Existing vault values win; missing secrets are seeded from the file. The map
preserves legacy secret names. No secret values are logged, even on failure.
With --discover-vault, secrets tagged nokvo-environment=production are also
discovered, so new variables can be added without editing the server's file.

Requires python-dotenv from backend/requirements.txt. Production runs this in
the API image through scripts/sync-secrets.sh, before migrations or restarts.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from dotenv.parser import Binding, parse_stream

#: Azure's OAuth2 endpoint and the audience for Key Vault data-plane calls.
LOGIN = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
SCOPE = "https://vault.azure.net/.default"
API_VERSION = "7.4"

TIMEOUT = 20
ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]*\Z")
SECRET_NAME = re.compile(r"[a-zA-Z0-9-]{1,127}\Z")
UNQUOTED_VALUE = re.compile(r"[a-zA-Z0-9_./:;=+?@,%~-]*\Z")
INVALID_VALUE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
MARKER = "# --- from Key Vault, written by scripts/pull-secrets.py ---"
PRODUCTION_TAG = "nokvo-environment"


class Failed(Exception):
    """Anything that should stop the deploy. The message never carries a value."""


class MissingSecret(Failed):
    """Only a 404 permits creating a secret; an access failure never does."""


def _post_form(url: str, form: dict[str, str]) -> dict:
    body = urllib.parse.urlencode(form).encode()
    request = urllib.request.Request(url, data=body, method="POST")
    request.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        # ⚠️ THE BODY IS NOT INCLUDED. An AAD error echoes the request, and the
        # request carries the client secret.
        raise Failed(f"token request refused: HTTP {exc.code}") from None
    except (OSError, ValueError):
        raise Failed("could not read a valid response from Azure AD") from None
    if not isinstance(payload, dict):
        raise Failed("Azure AD returned an invalid response")
    return payload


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
    if not isinstance(access, str) or not access:
        raise Failed("Azure AD returned no access token")
    return access


def secret(vault: str, name: str, access: str) -> str:
    url = f"https://{vault}.vault.azure.net/secrets/{name}?api-version={API_VERSION}"
    request = urllib.request.Request(url)
    request.add_header("Authorization", f"Bearer {access}")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise MissingSecret(f"{name!r} is not in the vault") from None
        if exc.code == 403:
            raise Failed(
                f"refused reading {name!r} — the service principal needs the "
                "secrets/getSecret permission on this vault"
            ) from None
        raise Failed(f"reading {name!r} failed: HTTP {exc.code}") from None
    except (OSError, ValueError):
        raise Failed(f"could not read a valid vault response for {name!r}") from None

    if not isinstance(payload, dict) or not isinstance(payload.get("value"), str):
        raise Failed(f"{name!r} exists but has no value")
    return payload["value"]


def vault_url(url: str, vault: str) -> urllib.parse.SplitResult:
    """Validate URLs from the list API before sending them an access token."""
    try:
        parsed = urllib.parse.urlsplit(url)
        valid = (
            parsed.scheme == "https"
            and parsed.hostname == f"{vault}.vault.azure.net".lower()
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
            and not parsed.fragment
        )
    except ValueError:
        valid = False
    if not valid:
        raise Failed("vault returned an invalid secret-list URL")
    return parsed


def production_secrets(vault: str, access: str) -> list[str]:
    """List every page, selecting only explicitly marked production secrets."""
    url = f"https://{vault}.vault.azure.net/secrets?api-version={API_VERSION}"
    visited: set[str] = set()
    names: set[str] = set()
    while url:
        if vault_url(url, vault).path != "/secrets" or url in visited:
            raise Failed("vault returned an invalid secret-list continuation")
        visited.add(url)
        request = urllib.request.Request(url)
        request.add_header("Authorization", f"Bearer {access}")
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code == 403:
                raise Failed(
                    "refused listing secrets: deploy identity needs "
                    "secrets/readMetadata permission; see infra/README-secrets.md"
                ) from None
            raise Failed(f"listing secrets failed: HTTP {exc.code}") from None
        except (OSError, ValueError):
            raise Failed("could not read a valid vault secret list") from None
        if not isinstance(payload, dict) or not isinstance(payload.get("value"), list):
            raise Failed("vault returned an invalid secret list")
        for item in payload["value"]:
            if not isinstance(item, dict):
                raise Failed("vault returned invalid secret metadata")
            tags = item.get("tags") or {}
            if not isinstance(tags, dict):
                raise Failed("vault returned invalid secret tags")
            if tags.get(PRODUCTION_TAG) != "production":
                continue
            identifier = item.get("id")
            if not isinstance(identifier, str):
                raise Failed("vault returned an invalid production secret identifier")
            parsed = vault_url(identifier, vault)
            parts = parsed.path.split("/")
            if (
                len(parts) != 3 or parts[1] != "secrets"
                or not SECRET_NAME.fullmatch(parts[2]) or parsed.query
            ):
                raise Failed("vault returned an invalid production secret identifier")
            names.add(parts[2].lower())
        url = payload.get("nextLink")
        if url is not None and (not isinstance(url, str) or not url):
            raise Failed("vault returned an invalid secret-list continuation")
    return sorted(names)


def set_secret(vault: str, name: str, value: str, access: str) -> None:
    url = f"https://{vault}.vault.azure.net/secrets/{name}?api-version={API_VERSION}"
    request = urllib.request.Request(
        url, data=json.dumps({"value": value}).encode(), method="PUT"
    )
    request.add_header("Authorization", f"Bearer {access}")
    request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT):
            pass
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            raise Failed(
                f"refused creating {name!r}: deploy identity needs "
                "secrets/setSecret permission; see infra/README-secrets.md"
            ) from None
        raise Failed(f"creating {name!r} failed: HTTP {exc.code}") from None
    except OSError:
        raise Failed(f"could not reach the vault while creating {name!r}") from None


def bindings(text: str) -> list[Binding]:
    parsed = list(parse_stream(io.StringIO(text)))
    seen: set[str] = set()
    for index, item in enumerate(parsed):
        if item.error:
            raise Failed(f"invalid env syntax near line {item.original.line}")
        if item.key is None:
            continue
        if not ENV_NAME.fullmatch(item.key):
            raise Failed(f"invalid variable name near line {item.original.line}")
        if item.value is None:
            raise Failed(f"{item.key} needs an explicit value (use KEY= for empty)")
        if item.key in seen:
            raise Failed(f"duplicate variable {item.key}")
        if INVALID_VALUE.search(item.value):
            raise Failed(f"{item.key} contains an unsupported control character")
        # Compose supports \$ in double quotes; python-dotenv leaves that one
        # escape intact. All values otherwise stay literal (no shell expansion).
        if item.original.string.split("=", 1)[1].lstrip().startswith('"'):
            parsed[index] = item._replace(value=item.value.replace("\\$", "$"))
        seen.add(item.key)
    return parsed


def mapping(path: Path) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if (
            len(parts) != 2
            or not SECRET_NAME.fullmatch(parts[0])
            or not ENV_NAME.fullmatch(parts[1])
        ):
            raise Failed(f"invalid secret mapping at line {number}")
        pairs.append((parts[0], parts[1]))
    if not pairs:
        raise Failed(f"{path}: no mappings")
    if len({env for _, env in pairs}) != len(pairs):
        raise Failed("duplicate environment variable in secret mapping")
    if len({name.lower() for name, _ in pairs}) != len(pairs):
        raise Failed("duplicate vault secret in secret mapping")
    return pairs


def discovered_mapping(
    pairs: list[tuple[str, str]], local: dict[str, str]
) -> list[tuple[str, str]]:
    by_env = {env: name for name, env in pairs}
    by_secret = {name.lower(): env for name, env in pairs}
    for env in local:
        if env in by_env:
            continue
        name = env.lower().replace("_", "-")
        if not SECRET_NAME.fullmatch(name):
            raise Failed(f"{env} cannot be converted to a valid vault secret name")
        if name in by_secret:
            raise Failed(f"{env} and {by_secret[name]} map to the same vault secret")
        by_env[env] = name
        by_secret[name] = env
    return [(name, env) for env, name in by_env.items()]


def vault_mapping(
    pairs: list[tuple[str, str]], names: list[str]
) -> list[tuple[str, str]]:
    by_env = {env: name for name, env in pairs}
    by_secret = {name.lower(): env for name, env in pairs}
    for name in names:
        if name.lower() in by_secret:
            continue  # Explicit aliases and existing variables retain their names.
        env = name.upper().replace("-", "_")
        if not ENV_NAME.fullmatch(env):
            raise Failed(f"{name!r} cannot be converted to an environment variable")
        if env in by_env:
            raise Failed(f"multiple vault secrets map to {env}")
        by_env[env] = name
        by_secret[name.lower()] = env
    return [(name, env) for env, name in by_env.items()]


def env_value(value: str) -> str:
    if INVALID_VALUE.search(value):
        raise Failed("vault value contains an unsupported control character")
    if UNQUOTED_VALUE.fullmatch(value):
        return value
    # Double quotes agree on backslash escaping in Compose and python-dotenv;
    # escaped dollar signs prevent Compose from substituting runner variables.
    return json.dumps(value, ensure_ascii=False).replace("$", "\\$")


def validate_production_database(values: dict[str, str], policy_path: Path) -> None:
    """Keep production on its DigitalOcean database, even after a vault edit."""
    try:
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
        target = urllib.parse.urlsplit(values.get("DATABASE_URL", ""))
        valid = (
            values.get("ENVIRONMENT") == "production"
            and target.scheme == "postgresql+asyncpg"
            and isinstance(policy["hosts"], list)
            and target.hostname in policy["hosts"]
            and target.hostname.endswith(".db.ondigitalocean.com")
            and target.port == policy["port"]
            and target.path == "/" + policy["database"]
            and bool(target.username) and bool(target.password)
            and not target.fragment
            and urllib.parse.parse_qs(target.query).get("ssl") == ["require"]
        )
    except (ValueError, TypeError, KeyError, AttributeError):
        valid = False
    if not valid:
        raise Failed(
            "production must use the DigitalOcean database in "
            "infra/production-database.json with ENVIRONMENT=production and ssl=require"
        )


def merge(
    target: Path, values: dict[str, str], *, expected: str | None = None
) -> tuple[int, int]:
    """Replace complete dotenv bindings and commit the private file atomically."""
    existing = target.read_text(encoding="utf-8") if target.exists() else ""
    if expected is not None and existing != expected:
        raise Failed("environment file changed during sync; re-run the deploy")
    parsed = bindings(existing)
    replaced = sum(item.key in values for item in parsed)
    kept = "".join(
        item.original.string for item in parsed
        if item.key not in values and item.original.string.strip() != MARKER
    ).rstrip()
    body = kept + "\n\n" + MARKER + "\n"
    body += "".join(f"{key}={env_value(values[key])}\n" for key in sorted(values))

    fd, name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)

    return replaced, len(values) - replaced


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, help="env file to write")
    parser.add_argument("--map", type=Path, default=Path("infra/secrets.map"))
    parser.add_argument(
        "--sync-new", action="store_true",
        help="discover env variables and create missing vault secrets before pulling",
    )
    parser.add_argument(
        "--discover-vault", action="store_true",
        help="also load secrets tagged nokvo-environment=production",
    )
    parser.add_argument(
        "--database-policy", type=Path,
        help="require the resolved production database to match this JSON policy",
    )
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

    if not args.target.exists() and (args.sync_new or (not args.dry_run and not args.create)):
        print(f"refused: {args.target} does not exist", file=sys.stderr)
        print(
            "  Sync requires an existing production file. Provision it or migrate "
            "the old /opt/nokvo/.env; see infra/README-secrets.md.",
            file=sys.stderr,
        )
        return 2

    try:
        original = args.target.read_text(encoding="utf-8") if args.target.exists() else ""
        local = {item.key: item.value for item in bindings(original) if item.key is not None}
        pairs = mapping(args.map)
        if args.sync_new:
            pairs = discovered_mapping(pairs, local)
        access = token(
            os.environ["AZURE_TENANT_ID"],
            os.environ["AZURE_CLIENT_ID"],
            os.environ["AZURE_CLIENT_SECRET"],
        )
        discovered: set[str] = set()
        if args.discover_vault:
            names = production_secrets(vault, access)
            discovered = set(names)
            pairs = vault_mapping(pairs, names)
        values: dict[str, str] = {}
        pending: list[tuple[str, str]] = []
        # Validate every read before writing anything. A denied read is not a
        # missing secret, and must never trigger an upload of a stale value.
        for name, env in pairs:
            try:
                values[env] = secret(vault, name, access)
            except MissingSecret:
                # A secret listed moments ago must not be recreated from stale
                # local data if another writer deleted it during this sync.
                if not args.sync_new or env not in local or name.lower() in discovered:
                    raise
                values[env] = local[env]
                pending.append((name, env))
            env_value(values[env])

        if args.database_policy:
            validate_production_database(values, args.database_policy)
        print(f"resolved {len(values)} variables from {vault}; {len(pending)} to create")
        added_names = sorted(values.keys() - local.keys())
        edited_names = sorted(env for env in values if env in local and values[env] != local[env])
        print("env additions: " + (", ".join(added_names) or "none"))
        print("env updates: " + (", ".join(edited_names) or "none"))
        if args.dry_run:
            print("would create: " + (", ".join(env for _, env in pending) or "none"))
            print(f"dry run: vault and {args.target} not written")
            return 0

        for name, env in pending:
            # Recheck in case another writer populated the name during preflight.
            # Key Vault has no atomic create-if-absent operation; deployments
            # are serialized and manual rotations must not overlap first import.
            try:
                values[env] = secret(vault, name, access)
            except MissingSecret:
                set_secret(vault, name, values[env], access)
                values[env] = secret(vault, name, access)
                print(f"created {env} as {name}")

        if args.database_policy:
            validate_production_database(values, args.database_policy)
        replaced, added = merge(args.target, values, expected=original)
    except Failed as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    except (OSError, UnicodeError):
        print("refused: could not read or atomically write the environment files", file=sys.stderr)
        return 1
    print(f"wrote {args.target} ({replaced} replaced, {added} added)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
