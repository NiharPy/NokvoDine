"""Run the permission installer against a fake CLI, never a real Azure login."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("existing", [False, True])
def test_secret_sync_role_is_created_or_updated_without_duplicate_assignments(tmp_path, existing):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"existing": existing, "calls": []}))
    fake = tmp_path / "az"
    fake.write_text(f"#!{sys.executable}\n" + '''
import json, os, sys
from pathlib import Path
path = Path(os.environ["NOKVO_TEST_AZ_STATE"])
state = json.loads(path.read_text())
args = sys.argv[1:]
state["calls"].append(args)
command = args[:3]
if command == ["role", "definition", "list"]:
    print("test-role-id" if state["existing"] else "")
elif command in [["role", "definition", "create"], ["role", "definition", "update"]]:
    source = args[args.index("--role-definition") + 1]
    definition = json.loads(source if source.startswith("{") else Path(source).read_text())
    assert set(definition["DataActions"]) == {
        "Microsoft.KeyVault/vaults/secrets/readMetadata/action",
        "Microsoft.KeyVault/vaults/secrets/getSecret/action",
        "Microsoft.KeyVault/vaults/secrets/setSecret/action",
    }
    assert definition["Actions"] == []
    if command[-1] == "update":
        assert definition["id"] == (
            "/subscriptions/82cdccc8-4766-4436-8162-d67f956fbb25"
            "/providers/Microsoft.Authorization/roleDefinitions/test-role-id"
        )
        assert definition["roleName"] == "Nokvo Dine Production Secret Sync"
    else:
        print("test-role-id")
elif command == ["ad", "sp", "show"]:
    print("test-object-id")
elif command == ["role", "assignment", "list"]:
    print(1 if state["existing"] else 0)
elif command == ["role", "assignment", "create"]:
    assert args[args.index("--role") + 1] == "test-role-id"
    assert args[args.index("--scope") + 1].endswith("/vaults/nokvo-dine-kv-82cdcc")
else:
    raise AssertionError(args)
path.write_text(json.dumps(state))
''')
    fake.chmod(0o755)
    result = subprocess.run(
        ["bash", str(ROOT / "infra/configure-secret-sync.sh")],
        capture_output=True, text=True,
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
             "NOKVO_TEST_AZ_STATE": str(state)},
    )
    assert result.returncode == 0, result.stderr
    calls = [args[:3] for args in json.loads(state.read_text())["calls"]]
    if existing:
        assert ["role", "definition", "update"] in calls
        assert ["role", "definition", "create"] not in calls
        assert ["role", "assignment", "create"] not in calls
    else:
        assert ["role", "definition", "create"] in calls
        assert ["role", "assignment", "create"] in calls
