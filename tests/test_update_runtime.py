from __future__ import annotations

import os
import re
import stat
import subprocess
from pathlib import Path


ROOT = Path(__file__).parents[1]


def load_update_function(tmp_path: Path, monkeypatch) -> Path:
    script = (ROOT / "ct/hammerhead-karoo-mcp.sh").read_text()
    match = re.search(r"^update_alpine\(\) \{.*?^\}", script, re.MULTILINE | re.DOTALL)
    assert match is not None
    function = match.group(0)
    function = function.replace("/opt/hammerhead-karoo-mcp", str(tmp_path / "opt/hammerhead-karoo-mcp"))
    function = function.replace("/etc/hammerhead-karoo-mcp.env", str(tmp_path / "env"))
    function = function.replace("https://codeload.github.com/Limbeckx/KarooMCP/tar.gz/main", "fixture://source")
    path = tmp_path / "update-function.sh"
    path.write_text(function)
    return path


def run_update(tmp_path: Path, function: Path, failure: str = "", setup: str = "") -> subprocess.CompletedProcess[str]:
    harness = tmp_path / "run-update.sh"
    harness.write_text(
        r'''#!/usr/bin/env bash
set -Eeuo pipefail
trap 'printf "ERR_TRAP line=%s command=%s\n" "$LINENO" "$BASH_COMMAND" >>"$ROOT/err-calls"' ERR
ROOT=$1
FAILURE=${2:-}
SETUP=${3:-}
mkdir -p "$ROOT/opt/hammerhead-karoo-mcp" "$ROOT/fixture"
printf old >"$ROOT/opt/hammerhead-karoo-mcp/version"
printf new >"$ROOT/fixture/version"
if [[ $SETUP == stale-backup ]]; then
 printf only-recovery-copy >"$ROOT/opt/hammerhead-karoo-mcp.env.update-backup"
 printf legacy-recovery-copy >"$ROOT/opt/hammerhead-karoo-mcp.env.update-backup.legacy"
else
 printf secret >"$ROOT/env"
fi
printf data >"$ROOT/data"
mkdir -p "$ROOT/opt/hammerhead-karoo-mcp-python"
msg_info() { :; }
msg_ok() { :; }
msg_error() { printf 'ERROR: %s\n' "$*" >&2; }
STD=""
setup_uv() { :; }
mktemp() {
  local path="$ROOT/opt/hammerhead-karoo-mcp.env.update-backup.current"
  : >"$path"
  printf '%s\n' "$path"
}
rm() {
  printf 'rm %s failure=%s\n' "$*" "$FAILURE" >>"$ROOT/rm-calls"
  if [[ $FAILURE == rollbackremove && $* == *-rf* && $* == *hammerhead-karoo-mcp && $* != *hammerhead-karoo-mcp.new* && $* != *hammerhead-karoo-mcp.old* && $* != *.update-backup* ]]; then
    printf 'rollback-remove-attempted\n' >>"$ROOT/rm-calls"
    return 49
  fi
  command rm "$@"
}
uv() {
  printf '%s\n' "$PWD" >>"$ROOT/uv-directories"
  [[ $FAILURE == uv ]] && return 42
  mkdir -p .venv/bin
  printf '#!/bin/sh\nexit 0\n' >.venv/bin/hammerhead-karoo-mcp
  chmod +x .venv/bin/hammerhead-karoo-mcp
}
chown() {
  [[ $FAILURE == chown ]] && return 48
  return 0
}
chmod() { return 0; }
cp() {
  printf 'cp %s failure=%s\n' "$*" "$FAILURE" >>"$ROOT/cp-calls"
  if [[ $FAILURE == configbackup && $* == *.update-backup.current ]]; then
    return 50
  fi
  command cp "$@"
}
mv() {
  printf 'mv %s -> %s failure=%s\n' "${1:-}" "${2:-}" "$FAILURE" >>"$ROOT/mv-calls"
  if [[ $FAILURE == secondmove && $1 == *.new && $2 == */hammerhead-karoo-mcp ]]; then
    return 47
  fi
  command mv "$@"
}
rc-service() {
  if [[ $FAILURE == rollbackremove && $2 == start && -f $ROOT/opt/hammerhead-karoo-mcp/version && $(cat "$ROOT/opt/hammerhead-karoo-mcp/version") == new ]]; then
    return 45
  fi
  if [[ $FAILURE == start && $2 == start && -f $ROOT/opt/hammerhead-karoo-mcp/version && $(cat "$ROOT/opt/hammerhead-karoo-mcp/version") == new ]]; then
    return 45
  fi
  return 0
}
curl() {
  if [[ $1 == -fsSL ]]; then
    [[ $FAILURE == download ]] && return 22
    tar -C "$ROOT/fixture" -czf - .
    return
  fi
  [[ $FAILURE == unhealthy ]] && return 22
  return 0
}
sleep() { :; }
source "$ROOT/update-function.sh"
update_alpine
'''
    )
    harness.chmod(harness.stat().st_mode | stat.S_IXUSR)
    env = os.environ.copy()
    env["ROOT"] = str(tmp_path)
    return subprocess.run(
        ["bash", str(harness), str(tmp_path), failure, setup],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )


def test_update_syncs_at_final_path_and_preserves_external_state(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function)

    assert result.returncode == 0, result.stderr
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    assert (active / "version").read_text() == "new"
    assert (active / ".venv/bin/hammerhead-karoo-mcp").is_file()
    assert (tmp_path / "uv-directories").read_text().splitlines() == [str(active)]
    assert (tmp_path / "env").read_text() == "secret"
    assert (tmp_path / "data").read_text() == "data"


def test_update_restores_old_tree_when_final_sync_fails(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function, "uv")

    assert result.returncode != 0
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    assert (active / "version").read_text() == "old"
    assert (tmp_path / "env").read_text() == "secret"
    assert (tmp_path / "data").read_text() == "data"


def test_update_restores_old_tree_when_new_service_is_unhealthy(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function, "unhealthy")

    assert result.returncode != 0
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    assert (active / "version").read_text() == "old"
    assert (tmp_path / "env").read_text() == "secret"
    assert (tmp_path / "data").read_text() == "data"


def test_failed_staging_move_preserves_active_installation(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function, "secondmove")

    assert result.returncode != 0
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    assert (active / "version").read_text() == "old"
    assert (tmp_path / "env").read_text() == "secret"
    assert (tmp_path / "data").read_text() == "data"
    assert "failure=secondmove" in (tmp_path / "mv-calls").read_text()
    assert not (tmp_path / "opt/hammerhead-karoo-mcp.env.update-backup.current").exists()


def test_download_failure_preserves_active_installation(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function, "download")

    assert result.returncode != 0
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    assert (active / "version").read_text() == "old"
    assert not (tmp_path / "uv-directories").exists()
    assert (tmp_path / "env").read_text() == "secret"
    assert (tmp_path / "data").read_text() == "data"


def test_rollback_remove_failure_preserves_previous_tree_for_manual_recovery(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function, "rollbackremove")

    assert result.returncode != 0
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    previous = tmp_path / "opt/hammerhead-karoo-mcp.old"
    assert (active / "version").read_text() == "new"
    assert (previous / "version").read_text() == "old"
    assert (tmp_path / "env").read_text() == "secret"
    assert (tmp_path / "data").read_text() == "data"
    assert "rollback-remove-attempted" in (tmp_path / "rm-calls").read_text()
    assert "could not be removed" in result.stderr


def test_update_restores_old_tree_when_ownership_change_fails(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function, "chown")

    assert result.returncode != 0
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    assert (active / "version").read_text() == "old"
    assert (tmp_path / "env").read_text() == "secret"
    assert (tmp_path / "data").read_text() == "data"


def test_update_restores_old_tree_when_service_start_fails(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function, "start")

    assert result.returncode != 0
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    assert (active / "version").read_text() == "old"
    assert (tmp_path / "env").read_text() == "secret"
    assert (tmp_path / "data").read_text() == "data"


def test_config_backup_failure_leaves_active_installation_untouched(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function, "configbackup")

    assert result.returncode != 0
    assert (tmp_path / "opt/hammerhead-karoo-mcp/version").read_text() == "old"
    assert (tmp_path / "env").read_text() == "secret"
    assert not (tmp_path / "uv-directories").exists()
    assert "failure=configbackup" in (tmp_path / "cp-calls").read_text()
    assert not (tmp_path / "opt/hammerhead-karoo-mcp.env.update-backup.current").exists()


def test_successful_update_removes_temporary_config_backup(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function)

    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "opt/hammerhead-karoo-mcp.env.update-backup.current").exists()
    assert (tmp_path / "env").read_text() == "secret"


def test_failed_backup_preserves_stale_recovery_copy(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    stale_backup = tmp_path / "opt/hammerhead-karoo-mcp.env.update-backup"
    other_stale_backup = tmp_path / "opt/hammerhead-karoo-mcp.env.update-backup.legacy"

    result = run_update(tmp_path, function, "configbackup", "stale-backup")

    assert result.returncode != 0
    assert stale_backup.read_text() == "only-recovery-copy"
    assert other_stale_backup.read_text() == "legacy-recovery-copy"
