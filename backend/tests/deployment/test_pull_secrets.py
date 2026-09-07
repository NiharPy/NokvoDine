"""`scripts/pull-secrets.py` — the part that can damage production.

⚠️ THE FETCH IS NOT WHAT THESE TEST. A wrong token or a missing secret fails the
deploy loudly, which is the easy failure. The dangerous one is the WRITE: this
script rewrites `/opt/nokvo/.env.prod`, the file holding every credential the product
runs on, and the ways it could go wrong are silent — dropping a key nobody
mapped, leaving two lines for one variable, or writing half a file when the
network dies mid-run.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "pull_secrets",
    Path(__file__).resolve().parents[2].parent / "scripts" / "pull-secrets.py",
)
pull = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(pull)


ORIGINAL = """# production
DATABASE_URL=postgresql://OLD
META_ACCESS_TOKEN=keep-me
SMTP_PASSWORD=keep-me-too
# DATABASE_URL=a commented decoy
SECRET_KEY=old-secret
"""


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    path = tmp_path / ".env"
    path.write_text(ORIGINAL, encoding="utf-8")
    return path


def test_unmapped_secrets_are_left_alone(env_file: Path):
    """⚠️ THE WHOLE INCREMENTAL MIGRATION DEPENDS ON THIS. `infra/secrets.map`
    starts with four entries and `/opt/nokvo/.env.prod` holds dozens of values; if a
    run dropped everything it did not fetch, the first deploy would take the
    product down and the vault would have to be populated perfectly first."""
    pull.merge(env_file, {"DATABASE_URL": "postgresql://NEW"})

    text = env_file.read_text()
    assert "META_ACCESS_TOKEN=keep-me" in text
    assert "SMTP_PASSWORD=keep-me-too" in text


def test_a_mapped_key_is_replaced_not_duplicated(env_file: Path):
    """⚠️ TWO LINES FOR ONE VARIABLE IS "THE CREDENTIALS ARE WRONG" WITH BOTH
    VALUES LOOKING CORRECT — which one wins depends on how the file is read.
    The same rule `set-spaces.sh` and `set-smtp.sh` are written to."""
    pull.merge(env_file, {"DATABASE_URL": "postgresql://NEW"})

    lines = [
        line for line in env_file.read_text().splitlines()
        if line.startswith("DATABASE_URL=")
    ]
    assert lines == ["DATABASE_URL=postgresql://NEW"]


def test_a_commented_line_is_not_mistaken_for_a_setting(env_file: Path):
    """`# DATABASE_URL=...` is a note somebody left, not a value to replace."""
    pull.merge(env_file, {"DATABASE_URL": "postgresql://NEW"})

    assert "# DATABASE_URL=a commented decoy" in env_file.read_text()


def test_a_new_secret_is_added(env_file: Path):
    replaced, added = pull.merge(env_file, {"BRAND_NEW": "value"})

    assert (replaced, added) == (0, 1)
    assert "BRAND_NEW=value" in env_file.read_text()


def test_the_file_stays_private(env_file: Path):
    """It holds every credential the product runs on."""
    env_file.chmod(0o644)

    pull.merge(env_file, {"DATABASE_URL": "x"})

    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


def test_no_temporary_file_is_left_behind(env_file: Path):
    pull.merge(env_file, {"DATABASE_URL": "x"})

    assert [p.name for p in env_file.parent.iterdir()] == [".env"]


def test_a_missing_target_is_created(tmp_path: Path):
    """A fresh droplet has no env file yet, and that is not an error."""
    target = tmp_path / ".env"

    pull.merge(target, {"DATABASE_URL": "x"})

    assert target.read_text().endswith("DATABASE_URL=x\n")


def test_values_are_written_verbatim(env_file: Path):
    """⚠️ NOT QUOTED, NOT ESCAPED. A connection string carries `=`, `;`, `/` and
    `+`; pydantic-settings reads the first `=` as the separator and the rest as
    the value, so anything clever here would corrupt exactly the secrets that
    matter most."""
    value = "endpoint=sb://x.net/;SharedAccessKey=abc+def/ghi=;EntityPath=orders"

    pull.merge(env_file, {"EVENT_HUBS_CONNECTION_STRING": value})

    assert f"EVENT_HUBS_CONNECTION_STRING={value}" in env_file.read_text()


# ------------------------------------------------------------- the mapping


def test_the_shipped_mapping_parses():
    """It is edited by hand on the way to a deploy, so a typo in it should fail
    here rather than at 2am on the droplet."""
    path = Path(__file__).resolve().parents[2].parent / "infra" / "secrets.map"

    pairs = pull.mapping(path)

    assert ("database-url", "DATABASE_URL") in pairs
    assert ("spaces-key", "SPACES_KEY") in pairs
    assert ("spaces-secret", "SPACES_SECRET") in pairs
    assert ("spaces-bucket", "SPACES_BUCKET") in pairs
    assert ("spaces-region", "SPACES_REGION") in pairs
    assert all(env.isupper() for _, env in pairs), "env vars are upper case"
    assert len({env for _, env in pairs}) == len(pairs), "one source per variable"


def test_a_malformed_mapping_line_is_refused(tmp_path: Path):
    bad = tmp_path / "secrets.map"
    bad.write_text("database-url DATABASE_URL extra-column\n")

    with pytest.raises(pull.Failed):
        pull.mapping(bad)


def test_an_empty_mapping_is_refused(tmp_path: Path):
    """Silently fetching nothing would report success and change nothing."""
    empty = tmp_path / "secrets.map"
    empty.write_text("# only comments\n")

    with pytest.raises(pull.Failed):
        pull.mapping(empty)


@pytest.fixture
def vault(monkeypatch, tmp_path):
    """Exercise the CLI and real HTTP encoding against an in-memory vault."""
    values = {"database-url": "postgresql://rotated", "session-secret-key": "rotated-key"}
    writes = []
    errors = {}
    target = tmp_path / ".env.prod"
    target.write_text("DATABASE_URL=postgresql://stale\nSECRET_KEY=stale-key\n")
    aliases = tmp_path / "secrets.map"
    aliases.write_text("database-url DATABASE_URL\nsession-secret-key SECRET_KEY\n")
    for key, value in {
        "AZURE_TENANT_ID": "test-tenant", "AZURE_CLIENT_ID": "test-client",
        "AZURE_CLIENT_SECRET": "do-not-log-this", "AZURE_KEY_VAULT": "test-vault",
    }.items():
        monkeypatch.setenv(key, value)

    def request(req, timeout):
        assert timeout == pull.TIMEOUT
        if req.get_method() == "POST":
            return io.BytesIO(json.dumps({"access_token": "test-token"}).encode())
        assert req.get_header("Authorization") == "Bearer test-token"
        name = req.full_url.split("/secrets/", 1)[1].split("?", 1)[0]
        code = errors.get((req.get_method(), name))
        if code is not None:
            raise urllib.error.HTTPError(req.full_url, code, "private response body", {}, None)
        if req.get_method() == "PUT":
            value = json.loads(req.data)["value"]
            writes.append((name, value))
            values[name] = value
        if name not in values:
            raise urllib.error.HTTPError(req.full_url, 404, "missing", {}, None)
        return io.BytesIO(json.dumps({"value": values[name]}).encode())

    monkeypatch.setattr(pull.urllib.request, "urlopen", request)

    def run(*extra):
        monkeypatch.setattr(sys, "argv", [
            "pull-secrets.py", str(target), "--map", str(aliases), "--sync-new", *extra,
        ])
        return pull.main()

    return target, values, writes, errors, run


def parsed_values(path):
    return {item.key: item.value for item in pull.bindings(path.read_text()) if item.key}


PRODUCTION_POLICY = Path(__file__).resolve().parents[3] / "infra/production-database.json"
PRODUCTION_HOST = "private-nokvo-pg-do-user-43410294-0.f.db.ondigitalocean.com"
PRODUCTION_URL = f"postgresql+asyncpg://deploy:hidden-password@{PRODUCTION_HOST}:25060/nokvo_prod?ssl=require"


@pytest.fixture
def production_vault(vault):
    target, values, _, _, _ = vault
    values["database-url"] = PRODUCTION_URL
    values["environment"] = "production"
    target.write_text(f"DATABASE_URL={PRODUCTION_URL}\nSECRET_KEY=stale-key\nENVIRONMENT=production\n")
    return vault


@pytest.mark.parametrize("host", [PRODUCTION_HOST, PRODUCTION_HOST.removeprefix("private-")])
def test_production_database_accepts_the_configured_do_cluster(production_vault, host):
    target, values, writes, _, run = production_vault
    values["database-url"] = PRODUCTION_URL.replace(PRODUCTION_HOST, host)
    assert run("--database-policy", str(PRODUCTION_POLICY)) == 0
    assert parsed_values(target)["DATABASE_URL"] == values["database-url"]
    assert writes == []


@pytest.mark.parametrize("url", [
    PRODUCTION_URL.replace(PRODUCTION_HOST, "nokvo-dine-pg-test.postgres.database.azure.com"),
    PRODUCTION_URL.replace(PRODUCTION_HOST, "another-cluster.db.ondigitalocean.com"),
    PRODUCTION_URL.replace("nokvo_prod", "nokvo_dev"),
    PRODUCTION_URL.replace(":25060/", ":5432/"),
    PRODUCTION_URL.replace(":25060/", ":invalid/"),
    PRODUCTION_URL.replace("ssl=require", "ssl=disable"),
    PRODUCTION_URL.replace("?ssl=require", ""),
    PRODUCTION_URL.replace("postgresql+asyncpg", "postgresql"),
    PRODUCTION_URL.replace("deploy:hidden-password@", ""),
])
def test_wrong_production_database_stops_sync_before_any_write(production_vault, url, capsys):
    target, values, writes, _, run = production_vault
    original = target.read_text() + "LOCAL_NEW=local-value\n"
    target.write_text(original)
    values["database-url"] = url
    assert run("--database-policy", str(PRODUCTION_POLICY)) == 1
    assert target.read_text() == original
    assert writes == []
    output = capsys.readouterr()
    assert "production must use the DigitalOcean database" in output.err
    assert "hidden-password" not in output.out + output.err


def test_production_database_refuses_development_environment(production_vault):
    target, values, writes, _, run = production_vault
    original = target.read_text()
    values["environment"] = "development"
    assert run("--database-policy", str(PRODUCTION_POLICY), "--dry-run") == 1
    assert target.read_text() == original
    assert writes == []


def test_production_database_is_checked_again_after_import_recheck(production_vault, monkeypatch):
    target, values, writes, _, run = production_vault
    original = target.read_text()
    del values["database-url"]
    original_secret = pull.secret

    def secret(vault_name, name, access):
        try:
            return original_secret(vault_name, name, access)
        except pull.MissingSecret:
            if name == "database-url":
                values[name] = PRODUCTION_URL.replace("nokvo_prod", "nokvo_dev")
            raise

    monkeypatch.setattr(pull, "secret", secret)
    assert run("--database-policy", str(PRODUCTION_POLICY)) == 1
    assert target.read_text() == original
    assert writes == []


def test_missing_database_policy_does_not_change_production(production_vault, tmp_path):
    target, _, writes, _, run = production_vault
    original = target.read_text()
    assert run("--database-policy", str(tmp_path / "missing.json")) == 1
    assert target.read_text() == original
    assert writes == []


@pytest.fixture
def vault_pages(vault, monkeypatch):
    """Add the real paginated list endpoint to the fake vault's get/set API."""
    first = f"https://test-vault.vault.azure.net/secrets?api-version={pull.API_VERSION}"
    pages = {first: {"value": []}}
    reads = []
    original = pull.urllib.request.urlopen

    def request(req, timeout):
        if pull.urllib.parse.urlsplit(req.full_url).path != "/secrets":
            return original(req, timeout)
        assert req.get_method() == "GET"
        assert req.get_header("Authorization") == "Bearer test-token"
        assert timeout == pull.TIMEOUT
        reads.append(req.full_url)
        payload = pages[req.full_url]
        if isinstance(payload, int):
            raise urllib.error.HTTPError(req.full_url, payload, "private list body", {}, None)
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(pull.urllib.request, "urlopen", request)
    return pages, first, reads


def production_item(name):
    return {
        "id": f"https://test-vault.vault.azure.net/secrets/{name}",
        "tags": {"nokvo-environment": "production"},
    }


def test_vault_discovery_adds_and_edits_variables_across_pages(vault, vault_pages, capsys):
    target, values, writes, _, run = vault
    pages, first, reads = vault_pages
    second = first.replace(".net/", ".net:443/") + "&$skiptoken=next"
    pages[first] = {"value": [production_item("new-provider-token")], "nextLink": second}
    pages[second] = {"value": [production_item("empty"), production_item("session-secret-key")]}
    values.update({"new-provider-token": "new $token # private", "empty": ""})

    assert run("--discover-vault") == 0
    assert reads == [first, second]
    assert writes == []
    assert parsed_values(target) == {
        "DATABASE_URL": "postgresql://rotated", "SECRET_KEY": "rotated-key",
        "NEW_PROVIDER_TOKEN": "new $token # private", "EMPTY": "",
    }
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    once = target.read_text()
    assert run("--discover-vault") == 0
    assert target.read_text() == once
    values["new-provider-token"] = "edited-in-vault"
    assert run("--discover-vault") == 0
    assert parsed_values(target)["NEW_PROVIDER_TOKEN"] == "edited-in-vault"
    assert writes == []
    output = capsys.readouterr()
    assert "new $token # private" not in output.out + output.err
    assert "edited-in-vault" not in output.out + output.err


def test_vault_discovery_ignores_unrelated_and_development_secrets(vault, vault_pages):
    target, _, writes, _, run = vault
    pages, first, _ = vault_pages
    development = production_item("development-token")
    development["tags"]["nokvo-environment"] = "development"
    pages[first]["value"] = [
        {"id": "https://test-vault.vault.azure.net/secrets/listen-connection-string"},
        development,
    ]
    # Values deliberately do not exist: any attempt to fetch these would fail.
    assert run("--discover-vault") == 0
    assert set(parsed_values(target)) == {"DATABASE_URL", "SECRET_KEY"}
    assert writes == []


def test_vault_discovery_dry_run_does_not_write(vault, vault_pages, capsys):
    target, values, writes, _, run = vault
    pages, first, _ = vault_pages
    pages[first]["value"] = [production_item("new-token")]
    values["new-token"] = "production-token"
    original = target.read_text()
    assert run("--discover-vault", "--dry-run") == 0
    assert target.read_text() == original
    assert writes == []
    output = capsys.readouterr().out
    assert "env additions: NEW_TOKEN" in output
    assert "env updates: DATABASE_URL, SECRET_KEY" in output
    assert "production-token" not in output


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_later_vault_page_failure_prevents_import_and_file_changes(vault, vault_pages, status, capsys):
    target, values, writes, _, run = vault
    pages, first, _ = vault_pages
    second = first + "&$skiptoken=next"
    pages[first] = {"value": [production_item("new-token")], "nextLink": second}
    pages[second] = status
    values["new-token"] = "private-vault-value"
    original = target.read_text() + "LOCAL_NEW=private-local-value\n"
    target.write_text(original)
    assert run("--discover-vault") == 1
    assert writes == []
    assert target.read_text() == original
    output = capsys.readouterr()
    assert "private" not in output.out + output.err


@pytest.mark.parametrize("name", ["secret-key", "1-invalid-env"])
def test_vault_name_collision_or_invalid_variable_prevents_all_writes(vault, vault_pages, name):
    target, _, writes, _, run = vault
    pages, first, _ = vault_pages
    pages[first]["value"] = [production_item(name)]
    original = target.read_text() + "LOCAL_NEW=local-value\n"
    target.write_text(original)
    assert run("--discover-vault") == 1
    assert target.read_text() == original
    assert writes == []


@pytest.mark.parametrize("status", [403, 404])
def test_unreadable_discovered_secret_is_not_recreated_or_skipped(vault, vault_pages, status):
    target, _, writes, errors, run = vault
    pages, first, _ = vault_pages
    pages[first]["value"] = [production_item("new-token")]
    original = target.read_text() + "NEW_TOKEN=stale-local-value\nLOCAL_NEW=local-value\n"
    target.write_text(original)
    errors[("GET", "new-token")] = status
    assert run("--discover-vault") == 1
    assert writes == []
    assert target.read_text() == original


@pytest.mark.parametrize("payload", [
    [], {"value": {}}, {"value": [None]}, {"value": [{"tags": "invalid"}]},
    {"value": [{"tags": {"nokvo-environment": "production"}}]},
    {"value": [], "nextLink": 7}, {"value": [], "nextLink": ""},
    {"value": [], "nextLink": "https://other.vault.azure.net/secrets"},
    {"value": [], "nextLink": "http://test-vault.vault.azure.net/secrets"},
    {"value": [], "nextLink": "https://test-vault.vault.azure.net:444/secrets"},
    {"value": [], "nextLink": "https://test-vault.vault.azure.net/secrets/token"},
    {"value": [], "nextLink": "https://test-vault.vault.azure.net/secrets?api-version=7.4"},
])
def test_invalid_list_response_fails_before_any_followup_or_write(vault, vault_pages, payload, capsys):
    target, _, writes, _, run = vault
    pages, first, reads = vault_pages
    pages[first] = payload
    original = target.read_text()
    assert run("--discover-vault") == 1
    assert reads == [first]
    assert writes == []
    assert target.read_text() == original
    output = capsys.readouterr()
    assert "test-token" not in output.out + output.err


def test_vault_discovery_still_imports_new_local_variables(vault, vault_pages):
    target, values, writes, _, run = vault
    pages, first, _ = vault_pages
    pages[first]["value"] = [production_item("new-remote")]
    values["new-remote"] = "remote-value"
    target.write_text(target.read_text() + "NEW_LOCAL=local-value\n")
    assert run("--discover-vault") == 0
    assert writes == [("new-local", "local-value")]
    assert parsed_values(target)["NEW_REMOTE"] == "remote-value"
    assert parsed_values(target)["NEW_LOCAL"] == "local-value"


def test_new_variables_are_uploaded_and_subsequent_deploys_only_read(vault, capsys):
    target, values, writes, _, run = vault
    target.write_text(target.read_text() + "SMTP_PASSWORD='new $password # literal'\nEMPTY=\n")
    assert run() == 0
    assert writes == [("smtp-password", "new $password # literal"), ("empty", "")]
    assert parsed_values(target) == {
        "DATABASE_URL": "postgresql://rotated", "SECRET_KEY": "rotated-key",
        "SMTP_PASSWORD": "new $password # literal", "EMPTY": "",
    }
    once = target.read_text()
    assert run() == 0
    assert len(writes) == 2
    assert target.read_text() == once

    values["smtp-password"] = "rotated-in-vault"
    assert run() == 0
    assert parsed_values(target)["SMTP_PASSWORD"] == "rotated-in-vault"
    assert len(writes) == 2
    output = capsys.readouterr()
    for secret in ["new $password # literal", "rotated-in-vault", "do-not-log-this"]:
        assert secret not in output.out + output.err


def test_missing_legacy_secret_is_seeded_under_its_alias(vault):
    target, values, writes, _, run = vault
    del values["session-secret-key"]
    assert run() == 0
    assert writes == [("session-secret-key", "stale-key")]
    assert "secret-key" not in values


def test_dry_run_reads_but_writes_neither_vault_nor_file(vault):
    target, _, writes, _, run = vault
    original = target.read_text() + "SMTP_PASSWORD=private-new-value\n"
    target.write_text(original)
    target.chmod(0o640)
    assert run("--dry-run") == 0
    assert writes == []
    assert target.read_text() == original
    assert stat.S_IMODE(target.stat().st_mode) == 0o640


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_a_failed_read_prevents_all_writes_and_preserves_file(vault, status, capsys):
    target, _, writes, errors, run = vault
    original = target.read_text() + "FIRST_NEW=first-value\nLAST_NEW=last-value\n"
    target.write_text(original)
    errors[("GET", "last-new")] = status
    assert run() == 1
    assert writes == []
    assert target.read_text() == original
    output = capsys.readouterr()
    assert "private response body" not in output.out + output.err


def test_a_failed_upload_leaves_file_intact_and_retry_is_idempotent(vault):
    target, values, writes, errors, run = vault
    original = target.read_text() + "FIRST_NEW=first-value\nLAST_NEW=last-value\n"
    target.write_text(original)
    errors[("PUT", "last-new")] = 403
    assert run() == 1
    assert target.read_text() == original
    assert writes == [("first-new", "first-value")]
    errors.clear()
    assert run() == 0
    assert writes == [("first-new", "first-value"), ("last-new", "last-value")]
    assert values["last-new"] == "last-value"


def test_missing_secret_without_a_local_value_stops_before_upload(vault):
    target, values, writes, _, run = vault
    del values["session-secret-key"]
    original = "NEW_TOKEN=new-value\n"
    target.write_text(original)
    assert run() == 1
    assert writes == []
    assert target.read_text() == original


@pytest.mark.parametrize("content", [
    "TOKEN=private-first\nexport TOKEN=private-second\n",
    "TOKEN='unterminated-private-value\n",
    "bad-name=private-value\n",
    "TOKEN\n",
    "'private-invalid-name'=private-value\n",
])
def test_bad_input_fails_without_leaking_values_or_contacting_azure(vault, monkeypatch, content, capsys):
    target, _, writes, _, run = vault
    target.write_text(content)
    monkeypatch.setattr(pull, "token", lambda *args: pytest.fail("must validate before authentication"))
    assert run() == 1
    assert target.read_text() == content
    assert writes == []
    output = capsys.readouterr()
    assert "private" not in output.out + output.err


def test_automatic_alias_collision_fails_before_upload(vault):
    target, _, writes, _, run = vault
    target.write_text(target.read_text() + "SESSION_SECRET_KEY=another-value\n")
    assert run() == 1
    assert writes == []


def test_missing_credentials_cannot_silently_skip_sync(vault, monkeypatch):
    target, _, writes, _, run = vault
    original = target.read_text()
    monkeypatch.delenv("AZURE_CLIENT_ID")
    assert run() == 2
    assert writes == []
    assert target.read_text() == original


def test_sync_requires_existing_file_even_in_dry_run_or_create_mode(vault):
    target, _, writes, _, run = vault
    target.unlink()
    assert run("--dry-run") == 2
    assert run("--create") == 2
    assert not target.exists()
    assert writes == []


def test_concurrent_file_edit_is_not_lost(vault, monkeypatch):
    target, _, _, _, run = vault
    original_secret = pull.secret
    edited = target.read_text() + "ADDED_WHILE_SYNCING=keep-this\n"

    def secret(*args):
        target.write_text(edited)
        return original_secret(*args)

    monkeypatch.setattr(pull, "secret", secret)
    assert run() == 1
    assert target.read_text() == edited


def test_secret_created_during_preflight_is_not_overwritten(vault, monkeypatch):
    target, values, writes, _, run = vault
    target.write_text(target.read_text() + "NEW_TOKEN=stale-local\n")
    original_secret = pull.secret

    def secret(vault, name, access):
        try:
            return original_secret(vault, name, access)
        except pull.MissingSecret:
            values[name] = "created-by-another-writer"
            raise

    monkeypatch.setattr(pull, "secret", secret)
    assert run() == 0
    assert writes == []
    assert parsed_values(target)["NEW_TOKEN"] == "created-by-another-writer"


def test_quoted_values_comments_and_multiline_bindings_are_preserved(tmp_path):
    target = tmp_path / ".env.prod"
    target.write_text("# heading\nexport FLOW_PRIVATE_KEY='old\nkey'\nKEEP='keep # this'\n")
    values = {
        "FLOW_PRIVATE_KEY": "new\nprivate\nkey",
        "TOKEN": "a$b ${UNSET} # hash 'quote' \\\\ backslash\\",
        "CORS_ORIGINS": '["https://example.org"]',
        "SMTP_FROM_NAME": "NOKVO Dine",
    }
    assert pull.merge(target, values) == (1, 3)
    assert parsed_values(target) == {"KEEP": "keep # this", **values}
    assert target.read_text().startswith("# heading\n")
    assert "old\nkey" not in target.read_text()


def test_serialized_values_reach_compose_unchanged(tmp_path):
    if shutil.which("docker") is None:
        pytest.skip("Docker Compose is not installed")
    version = subprocess.run(["docker", "compose", "version"], capture_output=True)
    if version.returncode:
        pytest.skip("Docker Compose is not installed")
    target = tmp_path / ".env.prod"
    compose = tmp_path / "compose.yml"
    compose.write_text('services:\n  api:\n    image: busybox\n    env_file: [.env.prod]\n')
    values = {
        "TOKEN": "literal $NAME ${NAME} # 'quote' \\\\ doubled \\ slash",
        "PRIVATE_KEY": "line1\nline2\n",
        "JSON_VALUE": '["https://example.org"]',
        "EMPTY": "",
        "TRAILING_SLASH": "trailing\\",
    }
    pull.merge(target, values)
    result = subprocess.run(
        ["docker", "compose", "--env-file", str(target), "-f", str(compose),
         "config", "--format", "json"],
        capture_output=True, text=True, env={**os.environ, "NAME": "must-not-expand"},
    )
    assert result.returncode == 0, result.stderr
    # Compose escapes dollars when rendering config so that the output can be
    # loaded again. The runtime environment itself has the original dollars.
    assert json.loads(result.stdout)["services"]["api"]["environment"] == {
        key: value.replace("$", "$$") for key, value in values.items()
    }


def test_atomic_write_failure_cleans_up_and_preserves_original(env_file, monkeypatch):
    original = env_file.read_text()

    def fail(*args):
        raise OSError("replace failed")

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError):
        pull.merge(env_file, {"SECRET_KEY": "new"})
    assert env_file.read_text() == original
    assert list(env_file.parent.iterdir()) == [env_file]
