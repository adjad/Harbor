"""The service's side of the encrypted vault (service/vault.py): refuse to start while
it is locked, find the engine outside it. Synthetic homes only, never ~/.moe."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from service import vault

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def user_home(tmp_path, monkeypatch):
    monkeypatch.delenv("HARBOR_HOME", raising=False)
    home = tmp_path / "user"
    (home / ".moe").mkdir(parents=True)
    return home


def write_state(user_home, **fields):
    record = {"schema_version": 1, "state": "active", "bundle": "/x/Harbor.sparsebundle",
              "mountpoint": str(user_home / ".moe")}
    record.update(fields)
    path = vault.state_path(user_home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record))
    return record


def test_off_without_a_record(user_home):
    assert vault.read_state(user_home) is None
    assert vault.locked_reason(user_home) is None
    vault.require_unlocked_or_exit(user_home)


def test_active_but_not_mounted_refuses(user_home):
    write_state(user_home)
    assert vault.locked_reason(user_home) == "Harbor's encrypted vault is locked"
    with pytest.raises(SystemExit) as exit_info:
        vault.require_unlocked_or_exit(user_home)
    assert exit_info.value.code == vault.LOCKED_EXIT == 76


def test_mounted_without_the_marker_refuses(user_home, monkeypatch):
    write_state(user_home)
    monkeypatch.setattr(vault.os.path, "ismount", lambda path: Path(path) == user_home / ".moe")
    assert vault.locked_reason(user_home) == "Harbor's encrypted vault is locked"
    (user_home / ".moe" / vault.MARKER).write_text("id")
    assert vault.locked_reason(user_home) is None


def test_a_marker_in_a_plain_folder_is_not_enough(user_home):
    write_state(user_home)
    (user_home / ".moe" / vault.MARKER).write_text("id")
    assert vault.locked_reason(user_home) == "Harbor's encrypted vault is locked"


@pytest.mark.parametrize("content", ["{", "[]", '{"schema_version": 2, "state": "active", "mountpoint": "/x"}',
                                     '{"schema_version": 1, "state": "on", "mountpoint": "/x"}',
                                     '{"schema_version": 1, "state": "active"}'])
def test_an_unreadable_record_refuses_never_counts_as_off(user_home, content):
    path = vault.state_path(user_home)
    path.parent.mkdir(parents=True)
    path.write_text(content)
    assert vault.locked_reason(user_home) == "Harbor's vault record can't be read"


def test_moving_in_refuses(user_home):
    write_state(user_home, state="migrating", step="staged")
    assert vault.locked_reason(user_home) == "Harbor is still moving its data into the vault"


def test_another_mountpoint_refuses(user_home, monkeypatch):
    write_state(user_home, mountpoint="/Volumes/Elsewhere")
    monkeypatch.setattr(vault.os.path, "ismount", lambda path: True)
    (user_home / ".moe" / vault.MARKER).write_text("id")
    assert vault.locked_reason(user_home) == "Harbor's encrypted vault is locked"


def test_harbor_home_override_is_never_the_vault(user_home, monkeypatch):
    write_state(user_home)
    monkeypatch.setenv("HARBOR_HOME", str(user_home / "sandbox"))
    assert vault.locked_reason(user_home) is None
    assert vault.engine_dir(Path("/default/engine"), user_home) == Path("/default/engine")


def test_engine_outside_the_vault_only_when_active(user_home):
    default = user_home / ".moe" / "engine"
    assert vault.engine_dir(default, user_home) == default
    write_state(user_home, state="migrating", engine="/elsewhere/engine")
    assert vault.engine_dir(default, user_home) == default
    write_state(user_home, engine="/elsewhere/engine")
    assert vault.engine_dir(default, user_home) == Path("/elsewhere/engine")
    write_state(user_home, engine="relative/engine")
    assert vault.engine_dir(default, user_home) == default


def test_the_vault_record_is_a_credential_root(user_home, monkeypatch):
    from service.safety import policy
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user_home))
    roots = policy._credential_roots()
    assert vault.support_dir(user_home) in roots


def test_service_main_refuses_before_any_other_import(user_home):
    """A locked vault stops service.main at its first lines, with the vault's exit status."""
    write_state(user_home)
    env = {k: v for k, v in os.environ.items() if k != "HARBOR_HOME"}
    env["HOME"] = str(user_home)
    result = subprocess.run([sys.executable, "-c", "import service.main"], cwd=ROOT, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == vault.LOCKED_EXIT, result.stderr[-500:]
    assert "encrypted vault is locked" in result.stderr
