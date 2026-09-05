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
import stat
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
