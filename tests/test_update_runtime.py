from __future__ import annotations

import os
import re
import shlex
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from test_community_scripts import emit


ROOT = Path(__file__).parents[1]
COMMIT = "76e4d2916fb56a12e6d3afaf528c991bbce69b56fbca4127c1a3fa18f9ae8b97"


def load_update_function(tmp_path: Path, monkeypatch=None, *, rendered: bool = False) -> Path:
    script_root = emit(tmp_path) if rendered else ROOT
    script = (script_root / "ct/hammerhead-karoo-mcp.sh").read_text()
    match = re.search(r"^update_alpine\(\) \{.*?^\}", script, re.MULTILINE | re.DOTALL)
    assert match is not None
    function = match.group(0)
    function = function.replace("/opt/hammerhead-karoo-mcp", str(tmp_path / "opt/hammerhead-karoo-mcp"))
    function = function.replace("/etc/hammerhead-karoo-mcp.env", str(tmp_path / "env"))
    function = function.replace("/etc/init.d/hammerhead-karoo-mcp", str(tmp_path / "etc/init.d/hammerhead-karoo-mcp"))
    function = function.replace("/usr/local/sbin/hammerhead-karoo-mcp-reconfigure", str(tmp_path / "usr/local/sbin/hammerhead-karoo-mcp-reconfigure"))
    path = tmp_path / "update-function.sh"
    path.write_text(function)
    return path


def run_update(
    tmp_path: Path,
    function: Path,
    failure: str = "",
    setup: str = "",
    *,
    host: str = "0.0.0.0",
    port: str = "3001",
    data_dir: Path | None = None,
    health_url: str = "http://127.0.0.1:3001/health",
    config_mode: int = 0o600,
    revision: str = "",
    resolved_revision: str = COMMIT,
    extra_config: str = "",
    legacy_app: bool = False,
    empty_managed_python: bool = False,
) -> subprocess.CompletedProcess[str]:
    data_dir = data_dir or tmp_path / "state"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "tokens.json").write_bytes(b"persistent fixture state\n")
    active_python = tmp_path / "opt/hammerhead-karoo-mcp/.venv/bin/python"
    active_python.parent.mkdir(parents=True, exist_ok=True)
    active_python.write_text(
        '#!/bin/sh\nprintf "legacy-python-called\\n" >>"$ROOT/runtime-probes"\nexit 97\n'
    )
    active_python.chmod(0o755)
    if setup != "stale-backup":
        settings = {
            "HAMMERHEAD_CLIENT_SECRET": "fixture's secret",
            "HAMMERHEAD_HOST": host,
            "HAMMERHEAD_PORT": port,
            "HAMMERHEAD_DATA_DIR": str(data_dir),
            "HAMMERHEAD_PUBLIC_BASE_URL": "https://karoo.example.test:8443",
        }
        config = tmp_path / "env"
        config.write_text("".join(f"export {name}={shlex.quote(value)}\n" for name, value in settings.items()))
        config.chmod(config_mode)
        (tmp_path / "expected-env").write_bytes(config.read_bytes())
        if extra_config:
            config.write_text(config.read_text() + extra_config)
            (tmp_path / "expected-env").write_bytes(config.read_bytes())
    if legacy_app:
        legacy_setup = tmp_path / "opt/hammerhead-karoo-mcp/src/hammerhead_karoo_mcp/setup.py"
        legacy_setup.parent.mkdir(parents=True)
        legacy_setup.write_text("class SetupError(RuntimeError):\n    pass\n")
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
mkdir -p "$ROOT/fixture/native/openrc"
cp "$FIXTURE_PREFLIGHT" "$ROOT/fixture/native/update_preflight.py"
cp "$FIXTURE_OPENRC_UNIT" "$ROOT/fixture/native/openrc/hammerhead-karoo-mcp"
cp "$FIXTURE_OPENRC_RECONFIGURE" "$ROOT/fixture/native/openrc/hammerhead-karoo-mcp-reconfigure"
mkdir -p "$ROOT/etc/init.d" "$ROOT/usr/local/sbin"
printf old-unit >"$ROOT/etc/init.d/hammerhead-karoo-mcp"
printf old-helper >"$ROOT/usr/local/sbin/hammerhead-karoo-mcp-reconfigure"
chmod 0600 "$ROOT/fixture/version"
if [[ $SETUP == stale-backup ]]; then
 printf only-recovery-copy >"$ROOT/opt/hammerhead-karoo-mcp.env.update-backup"
 printf legacy-recovery-copy >"$ROOT/opt/hammerhead-karoo-mcp.env.update-backup.legacy"
elif [[ $SETUP == previous-tree ]]; then
 mkdir -p "$ROOT/opt/hammerhead-karoo-mcp.old"
 printf recovery >"$ROOT/opt/hammerhead-karoo-mcp.old/version"
fi
printf data >"$ROOT/data"
mkdir -p "$ROOT/opt/hammerhead-karoo-mcp-python"
printf '#!/bin/sh\nexit 0\n' >"$ROOT/opt/hammerhead-karoo-mcp-python/secondary-executable"
mkdir -p "$ROOT/managed-python/bin"
cp "$PYTHON_TEST_DOUBLE" "$ROOT/managed-python/bin/python3.12"
chmod 0755 "$ROOT/managed-python/bin/python3.12"
chmod 0001 "$ROOT/opt/hammerhead-karoo-mcp-python/secondary-executable"
msg_info() { :; }
msg_ok() { :; }
msg_error() { printf 'ERROR: %s\n' "$*" >&2; }
STD=""
setup_uv() {
  if [[ $FAILURE == empty-managed ]]; then
    return 0
  fi
  mkdir -p "$UV_PYTHON_INSTALL_DIR/bin"
  printf '#!/bin/sh\nexec %s "$@"\n' "$MANAGED_PYTHON_DOUBLE" >"$UV_PYTHON_INSTALL_DIR/bin/python3.12"
  chmod 0755 "$UV_PYTHON_INSTALL_DIR/bin/python3.12"
}
run_contender() {
  local status=0
  (FAILURE=download; update_alpine) >"$ROOT/contender-out" 2>"$ROOT/contender-err" || status=$?
  printf '%s\n' "$status" >"$ROOT/contender-status"
  if [[ -d "$ROOT/opt/hammerhead-karoo-mcp.update-lock" ]]; then
    printf 'retained\n' >"$ROOT/lock-after-contender"
  fi
}
rm() {
  printf 'rm %s failure=%s\n' "$*" "$FAILURE" >>"$ROOT/rm-calls"
  if [[ $FAILURE == rollbackremove && $* == *-rf* && $* == *hammerhead-karoo-mcp && $* != *hammerhead-karoo-mcp.new* && $* != *hammerhead-karoo-mcp.old* && $* != *.update-backup* ]]; then
    printf 'rollback-remove-attempted\n' >>"$ROOT/rm-calls"
    return 49
  fi
  if [[ $FAILURE == @(openrc-cleanup|unhealthy-openrc-cleanup) && $1 == -rf && $2 == "$ROOT/opt/hammerhead-karoo-mcp.openrc-backup."* ]]; then
    printf 'openrc-cleanup-attempted\n' >>"$ROOT/rm-calls"
    return 52
  fi
  if [[ $FAILURE == overlap-rollback && $1 == -f && $2 == "$ROOT/opt/hammerhead-karoo-mcp.env.update-backup."* ]]; then
    run_contender
  fi
  command rm "$@"
}
uv() {
  printf '%s\n' "$PWD" >>"$ROOT/uv-directories"
  [[ $FAILURE == uv ]] && return 42
  if [[ ${1:-} == python && ${2:-} == install ]]; then
    mkdir -p "$UV_PYTHON_INSTALL_DIR/bin"
    printf '#!/bin/sh\nexec %s "$@"\n' "$MANAGED_PYTHON_DOUBLE" >"$UV_PYTHON_INSTALL_DIR/bin/python3.12"
    chmod 0755 "$UV_PYTHON_INSTALL_DIR/bin/python3.12"
    return
  fi
  mkdir -p .venv/bin
  printf '#!/bin/sh\nexit 0\n' >.venv/bin/hammerhead-karoo-mcp
  chmod 0100 .venv/bin/hammerhead-karoo-mcp
  chmod 0700 .venv
}
install() {
  printf 'install %s\n' "$*" >>"$ROOT/install-calls"
  if [[ $FAILURE == refresh-helper && $* == *native/openrc/hammerhead-karoo-mcp-reconfigure* ]]; then
    printf 'partial-helper-write\n' >"${!#}"
    return 47
  fi
  command install "$@"
}
chown() {
  printf '%s\n' "$*" >>"$ROOT/chown-calls"
  [[ $FAILURE == chown ]] && return 48
  return 0
}
cat() {
  if [[ ${1:-} == "$ROOT/env" ]]; then
    printf 'config-read failure=%s\n' "$FAILURE" >>"$ROOT/config-reads"
    [[ $FAILURE == configbackup ]] && return 50
    if [[ $FAILURE == overlap-before-swap ]]; then run_contender; fi
  fi
  command cat "$@"
}
mv() {
  printf 'mv %s -> %s failure=%s\n' "${1:-}" "${2:-}" "$FAILURE" >>"$ROOT/mv-calls"
  if [[ $FAILURE == secondmove && $1 == *.new && $2 == */hammerhead-karoo-mcp ]]; then
    return 47
  fi
  if [[ $FAILURE == restore-move && $1 == *.old && $2 == */hammerhead-karoo-mcp ]]; then
    printf 'restore-move-attempted\n' >>"$ROOT/mv-calls"
    return 47
  fi
  command mv "$@"
}
rc-service() {
  local version=missing
  if [[ -f $ROOT/opt/hammerhead-karoo-mcp/version ]]; then
    version=$(cat "$ROOT/opt/hammerhead-karoo-mcp/version")
  fi
  printf '%s %s\n' "$*" "$version" >>"$ROOT/service-calls"
  if [[ $FAILURE == rollback-stop && $2 == stop && $version == new ]]; then
    return 51
  fi
  if [[ $FAILURE == rollback-start && $2 == start ]]; then
    return 45
  fi
  if [[ $FAILURE == @(rollbackremove|restore-move|start|overlap-rollback) && $2 == start && $version == new ]]; then
    return 45
  fi
  return 0
}
curl() {
  case ${!#} in
    https://api.github.com/repos/*/commits/*)
      printf '%s\n' "${!#}" >>"$ROOT/source-calls"
      [[ $* == *'Accept: application/vnd.github.sha'* ]] || return 22
      printf '%s\n' "$RESOLVED_REVISION"
      return
      ;;
    https://codeload.github.com/*)
      printf '%s\n' "${!#}" >>"$ROOT/source-calls"
      [[ $FAILURE == download ]] && return 22
      tar -C "$ROOT/fixture" -czf - .
      return
      ;;
  esac
  printf '%s\n' "$*" >>"$ROOT/health-calls"
  [[ ${!#} == "$EXPECTED_HEALTH_URL" ]] || return 22
  local version
  version=$(cat "$ROOT/opt/hammerhead-karoo-mcp/version")
  local backups=removed
  if compgen -G "$ROOT/opt/hammerhead-karoo-mcp.env.update-backup.*" >/dev/null; then
    backups=retained
  fi
  printf '%s %s\n' "$version" "$backups" >>"$ROOT/health-versions"
  [[ $FAILURE == rollback-health ]] && return 22
  [[ $FAILURE == @(unhealthy|unhealthy-openrc-cleanup|rollback-stop) && $version == new ]] && return 22
  if [[ $* == *' -o /dev/null '* ]]; then
    printf 200
  elif [[ $FAILURE == wrong-health-body && $version == new ]]; then
    printf 'unrelated service\n200'
  else
    printf '{"status":"ok"}\n200'
  fi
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
    env["FIXTURE_PREFLIGHT"] = str(ROOT / "native/update_preflight.py")
    env["FIXTURE_OPENRC_UNIT"] = str(ROOT / "native/openrc/hammerhead-karoo-mcp")
    env["FIXTURE_OPENRC_RECONFIGURE"] = str(ROOT / "native/openrc/hammerhead-karoo-mcp-reconfigure")
    env["PYTHON_TEST_DOUBLE"] = sys.executable
    env["MANAGED_PYTHON_DOUBLE"] = sys.executable
    env["EXPECTED_HEALTH_URL"] = health_url
    env["RESOLVED_REVISION"] = resolved_revision
    env["var_karoo_revision"] = revision
    return subprocess.run(
        ["bash", str(harness), str(tmp_path), failure, setup],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )


def test_update_does_not_execute_environment_file(tmp_path: Path) -> None:
    marker = tmp_path / "environment-was-executed"
    result = run_update(
        tmp_path, load_update_function(tmp_path),
        extra_config=f"touch {shlex.quote(str(marker))}\n",
    )

    assert result.returncode != 0
    assert not marker.exists()
    assert not (tmp_path / "service-calls").exists()


def test_update_does_not_import_legacy_application(tmp_path: Path) -> None:
    result = run_update(tmp_path, load_update_function(tmp_path), legacy_app=True)

    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "runtime-probes").exists()


def test_update_installs_managed_python_before_preflight(tmp_path: Path) -> None:
    result = run_update(
        tmp_path, load_update_function(tmp_path),
        "empty-managed", empty_managed_python=True,
    )

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "opt/hammerhead-karoo-mcp/version").read_text() == "new"
    assert (tmp_path / "opt/hammerhead-karoo-mcp-python/bin/python3.12").exists()


def backups(tmp_path: Path) -> list[Path]:
    return list((tmp_path / "opt").glob("hammerhead-karoo-mcp.env.update-backup.*"))


@pytest.mark.parametrize("rendered", [False, True])
def test_update_restores_previous_openrc_files_after_partial_refresh(tmp_path: Path, rendered: bool) -> None:
    result = run_update(tmp_path, load_update_function(tmp_path, rendered=rendered), "refresh-helper")

    assert result.returncode != 0
    assert (tmp_path / "etc/init.d/hammerhead-karoo-mcp").read_bytes() == b"old-unit"
    assert (tmp_path / "usr/local/sbin/hammerhead-karoo-mcp-reconfigure").read_bytes() == b"old-helper"
    assert (tmp_path / "opt/hammerhead-karoo-mcp/version").read_text() == "old"
    assert not list((tmp_path / "opt").glob("hammerhead-karoo-mcp.openrc-backup.*"))


def test_update_refreshes_openrc_unit_and_reconfigure_helper(tmp_path: Path) -> None:
    result = run_update(tmp_path, load_update_function(tmp_path))

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "etc/init.d/hammerhead-karoo-mcp").read_bytes() == (
        ROOT / "native/openrc/hammerhead-karoo-mcp"
    ).read_bytes()
    assert (tmp_path / "usr/local/sbin/hammerhead-karoo-mcp-reconfigure").read_bytes() == (
        ROOT / "native/openrc/hammerhead-karoo-mcp-reconfigure"
    ).read_bytes()


@pytest.mark.parametrize("rendered", [False, True])
@pytest.mark.parametrize("failure", ["overlap-before-swap", "overlap-rollback"])
def test_update_rejects_a_contender_before_it_touches_the_runtime(tmp_path: Path, rendered: bool, failure: str) -> None:
    result = run_update(tmp_path, load_update_function(tmp_path, rendered=rendered), failure, revision=COMMIT)

    assert (tmp_path / "contender-status").read_text().strip() != "0"
    assert not (tmp_path / "runtime-probes").exists()
    assert len((tmp_path / "source-calls").read_text().splitlines()) == 1
    assert "lock" in (tmp_path / "contender-err").read_text()
    assert (tmp_path / "lock-after-contender").read_text() == "retained\n"
    assert not (tmp_path / "opt/hammerhead-karoo-mcp.update-lock").exists()
    if failure == "overlap-rollback":
        assert result.returncode != 0
        assert "previous installation restored and healthy" in result.stderr
        assert (tmp_path / "opt/hammerhead-karoo-mcp/version").read_text() == "old"
    else:
        assert result.returncode == 0, result.stderr
        assert (tmp_path / "opt/hammerhead-karoo-mcp/version").read_text() == "new"


@pytest.mark.parametrize("rendered", [False, True])
def test_update_resolves_default_ref_exactly_once_before_fetching_archive(tmp_path: Path, rendered: bool) -> None:
    result = run_update(tmp_path, load_update_function(tmp_path, rendered=rendered))
    assert result.returncode == 0, result.stderr
    repo = "example-owner/karoo-server" if rendered else "Limbeckx/KarooMCP"
    assert (tmp_path / "source-calls").read_text().splitlines() == [
        f"https://api.github.com/repos/{repo}/commits/main",
        f"https://codeload.github.com/{repo}/tar.gz/{COMMIT}",
    ]


@pytest.mark.parametrize("revision", ["deadbeef", ""])
def test_update_never_fetches_archive_with_invalid_commit(tmp_path: Path, revision: str) -> None:
    result = run_update(tmp_path, load_update_function(tmp_path), revision=revision, resolved_revision="not-a-commit")
    assert result.returncode != 0
    urls = (tmp_path / "source-calls").read_text().splitlines() if (tmp_path / "source-calls").exists() else []
    assert urls == ([] if revision else ["https://api.github.com/repos/Limbeckx/KarooMCP/commits/main"])
    assert not (tmp_path / "service-calls").exists()


@pytest.mark.parametrize("rendered", [False, True])
@pytest.mark.parametrize("failure", ["rollback-start", "rollback-health", "rollback-stop", "restore-move", "rollbackremove"])
def test_update_keeps_private_config_when_rollback_is_not_verified(tmp_path: Path, rendered: bool, failure: str) -> None:
    result = run_update(tmp_path, load_update_function(tmp_path, rendered=rendered), failure, config_mode=0o644)
    assert result.returncode != 0
    (backup,) = backups(tmp_path)
    (openrc_backup,) = list((tmp_path / "opt").glob("hammerhead-karoo-mcp.openrc-backup.*"))
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert backup.read_bytes() == (tmp_path / "expected-env").read_bytes()
    assert str(backup) in result.stderr
    assert str(openrc_backup) in result.stderr
    assert (tmp_path / "etc/init.d/hammerhead-karoo-mcp").read_bytes() == b"old-unit"
    assert (tmp_path / "usr/local/sbin/hammerhead-karoo-mcp-reconfigure").read_bytes() == b"old-helper"
    assert "previous installation restored and healthy" not in result.stderr
    service_calls = (tmp_path / "service-calls").read_text().splitlines()
    active = tmp_path / "opt/hammerhead-karoo-mcp/version"
    previous = tmp_path / "opt/hammerhead-karoo-mcp.old/version"
    if failure in {"rollback-stop", "rollbackremove"}:
        assert service_calls[-1] == "hammerhead-karoo-mcp stop new"
        assert active.read_text() == "new"
        assert previous.read_text() == "old"
        if failure == "rollbackremove":
            assert "rollback-remove-attempted" in (tmp_path / "rm-calls").read_text()
    elif failure == "restore-move":
        assert "restore-move-attempted" in (tmp_path / "mv-calls").read_text()
        assert not active.exists()
        assert previous.read_text() == "old"
    else:
        assert service_calls[-1] == "hammerhead-karoo-mcp start old"
        assert active.read_text() == "old"
        if failure == "rollback-health":
            assert "old retained" in (tmp_path / "health-versions").read_text().splitlines()


def test_rollback_reports_only_the_openrc_backup_that_remains(tmp_path: Path) -> None:
    result = run_update(tmp_path, load_update_function(tmp_path), "unhealthy-openrc-cleanup")

    assert result.returncode != 0
    assert not backups(tmp_path)
    (openrc_backup,) = list((tmp_path / "opt").glob("hammerhead-karoo-mcp.openrc-backup.*"))
    assert str(openrc_backup) in result.stderr
    assert "Private configuration backup kept at" not in result.stderr


def test_rollback_removes_private_backup_only_after_old_listener_is_healthy(tmp_path: Path) -> None:
    health_url = "http://192.0.2.31:4321/health"
    result = run_update(tmp_path, load_update_function(tmp_path), "unhealthy", host="192.0.2.31", port="4321", health_url=health_url)
    assert result.returncode != 0  # Update failed even though rollback succeeded.
    assert "previous installation restored and healthy" in result.stderr
    assert (tmp_path / "health-versions").read_text().splitlines()[-1] == "old retained"
    assert all(call.split()[-1] == health_url for call in (tmp_path / "health-calls").read_text().splitlines())
    assert not backups(tmp_path)


def test_update_rejects_an_unrelated_successful_health_response(tmp_path: Path) -> None:
    result = run_update(tmp_path, load_update_function(tmp_path), "wrong-health-body")
    assert result.returncode != 0
    assert (tmp_path / "opt/hammerhead-karoo-mcp/version").read_text() == "old"
    health_versions = (tmp_path / "health-versions").read_text().splitlines()
    assert health_versions[0] == "new retained"
    assert health_versions[-1] == "old retained"


def test_update_never_overwrites_a_previous_tree_left_for_manual_recovery(tmp_path: Path) -> None:
    result = run_update(tmp_path, load_update_function(tmp_path), setup="previous-tree")
    assert result.returncode != 0
    assert (tmp_path / "opt/hammerhead-karoo-mcp.old/version").read_text() == "recovery"
    assert not (tmp_path / "service-calls").exists()


def test_update_syncs_at_final_path_and_preserves_external_state(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function)

    assert result.returncode == 0, result.stderr
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    assert (active / "version").read_text() == "new"
    assert (active / ".venv/bin/hammerhead-karoo-mcp").is_file()
    assert (tmp_path / "uv-directories").read_text().splitlines() == [str(tmp_path), str(active)]
    assert (tmp_path / "env").read_bytes() == (tmp_path / "expected-env").read_bytes()
    assert (tmp_path / "data").read_text() == "data"
    assert (tmp_path / "state/tokens.json").read_bytes() == b"persistent fixture state\n"


@pytest.mark.parametrize("rendered", [False, True])
def test_update_normalizes_runtime_modes_for_an_unprivileged_service(tmp_path: Path, rendered: bool) -> None:
    result = run_update(tmp_path, load_update_function(tmp_path, rendered=rendered))
    assert result.returncode == 0, result.stderr
    app = tmp_path / "opt/hammerhead-karoo-mcp"
    python = tmp_path / "opt/hammerhead-karoo-mcp-python"
    assert stat.S_IMODE((app / "version").stat().st_mode) == 0o644
    assert stat.S_IMODE((app / ".venv").stat().st_mode) == 0o755
    assert stat.S_IMODE((app / ".venv/bin/hammerhead-karoo-mcp").stat().st_mode) == 0o755
    assert stat.S_IMODE((python / "secondary-executable").stat().st_mode) == 0o755
    assert f"root:root {app} {python}" in (tmp_path / "chown-calls").read_text()


@pytest.mark.parametrize("rendered", [False, True])
@pytest.mark.parametrize(
    ("host", "probe_host"),
    [("0.0.0.0", "127.0.0.1"), ("192.0.2.31", "192.0.2.31"), ("::", "[::1]"), ("2001:db8::1", "[2001:db8::1]"), ("localhost", "localhost")],
)
def test_update_probes_configured_bind_and_port_not_public_url(tmp_path: Path, rendered: bool, host: str, probe_host: str) -> None:
    function = load_update_function(tmp_path, rendered=rendered)
    persistent_dir = tmp_path / "custom state's directory"
    health_url = f"http://{probe_host}:4321/health"
    result = run_update(tmp_path, function, host=host, port="4321", data_dir=persistent_dir, health_url=health_url)
    assert result.returncode == 0, result.stderr
    health_calls = (tmp_path / "health-calls").read_text().splitlines()
    assert [call.split()[-1] for call in health_calls] == [health_url]
    assert all("--noproxy *" in call for call in health_calls)
    assert (persistent_dir / "tokens.json").read_bytes() == b"persistent fixture state\n"


@pytest.mark.parametrize(("host", "port"), [("localhost/path", "3001"), ("2001:::1", "3001"), ("0.0.0.0", "65536"), ("0.0.0.0", "3e3")])
def test_update_rejects_invalid_listener_before_service_or_runtime_changes(tmp_path: Path, host: str, port: str) -> None:
    result = run_update(tmp_path, load_update_function(tmp_path), host=host, port=port)
    assert result.returncode != 0
    assert "HAMMERHEAD_HOST" in result.stderr or "HAMMERHEAD_PORT" in result.stderr
    assert not (tmp_path / "service-calls").exists()
    assert all(".new" in call for call in (tmp_path / "rm-calls").read_text().splitlines())
    assert (tmp_path / "opt/hammerhead-karoo-mcp/version").read_text() == "old"
    assert (tmp_path / "env").read_bytes() == (tmp_path / "expected-env").read_bytes()
    assert (tmp_path / "data").read_text() == "data"
    assert not (tmp_path / "health-calls").exists()


@pytest.mark.parametrize("runtime_suffix", ["", "-python"])
def test_update_refuses_data_in_replaceable_trees(tmp_path: Path, runtime_suffix: str) -> None:
    data_dir = tmp_path / f"opt/hammerhead-karoo-mcp{runtime_suffix}/data"
    result = run_update(tmp_path, load_update_function(tmp_path), data_dir=data_dir)
    assert result.returncode != 0
    assert "HAMMERHEAD_DATA_DIR" in result.stderr
    assert (data_dir / "tokens.json").read_bytes() == b"persistent fixture state\n"
    assert all(".new" in call for call in (tmp_path / "rm-calls").read_text().splitlines())
    assert (tmp_path / "opt/hammerhead-karoo-mcp/version").read_text() == "old"
    assert not (tmp_path / "service-calls").exists()


def test_update_refuses_data_equal_to_update_lock(tmp_path: Path) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("update_preflight", ROOT / "native/update_preflight.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    config = tmp_path / "service.env"
    lock = tmp_path / "opt/hammerhead-karoo-mcp.update-lock"
    config.write_text(f"export HAMMERHEAD_DATA_DIR='{lock}'\n")
    with pytest.raises(module.PreflightError, match="overlap"):
        module.health_url(config, tmp_path / "app", tmp_path / "new", tmp_path / "old", tmp_path / "python", lock)


def test_update_refuses_data_reached_through_a_symlink_to_runtime(tmp_path: Path) -> None:
    runtime = tmp_path / "opt/hammerhead-karoo-mcp"
    runtime.mkdir(parents=True)
    alias = tmp_path / "data-alias"
    alias.symlink_to(runtime)
    result = run_update(tmp_path, load_update_function(tmp_path), data_dir=alias / "state")
    assert result.returncode != 0
    assert "HAMMERHEAD_DATA_DIR" in result.stderr
    assert (runtime / "state/tokens.json").read_bytes() == b"persistent fixture state\n"
    assert not (tmp_path / "service-calls").exists()


def test_update_restores_old_tree_when_final_sync_fails(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function, "uv")

    assert result.returncode != 0
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    assert (active / "version").read_text() == "old"
    assert (tmp_path / "env").read_bytes() == (tmp_path / "expected-env").read_bytes()
    assert (tmp_path / "data").read_text() == "data"


def test_update_restores_old_tree_when_new_service_is_unhealthy(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function, "unhealthy")

    assert result.returncode != 0
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    assert (active / "version").read_text() == "old"
    assert (tmp_path / "env").read_bytes() == (tmp_path / "expected-env").read_bytes()
    assert (tmp_path / "data").read_text() == "data"


def test_failed_staging_move_preserves_active_installation(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function, "secondmove")

    assert result.returncode != 0
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    assert (active / "version").read_text() == "old"
    assert (tmp_path / "env").read_bytes() == (tmp_path / "expected-env").read_bytes()
    assert (tmp_path / "data").read_text() == "data"
    assert "failure=secondmove" in (tmp_path / "mv-calls").read_text()
    assert not backups(tmp_path)


def test_download_failure_preserves_active_installation(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function, "download")

    assert result.returncode != 0
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    assert (active / "version").read_text() == "old"
    assert not (tmp_path / "uv-directories").exists()
    assert (tmp_path / "env").read_bytes() == (tmp_path / "expected-env").read_bytes()
    assert (tmp_path / "data").read_text() == "data"


def test_rollback_remove_failure_preserves_previous_tree_for_manual_recovery(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function, "rollbackremove")

    assert result.returncode != 0
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    previous = tmp_path / "opt/hammerhead-karoo-mcp.old"
    assert (active / "version").read_text() == "new"
    assert (previous / "version").read_text() == "old"
    assert (tmp_path / "env").read_bytes() == (tmp_path / "expected-env").read_bytes()
    assert (tmp_path / "data").read_text() == "data"
    assert "rollback-remove-attempted" in (tmp_path / "rm-calls").read_text()
    assert "could not be removed" in result.stderr


def test_update_restores_old_tree_when_ownership_change_fails(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function, "chown")

    assert result.returncode != 0
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    assert (active / "version").read_text() == "old"
    assert (tmp_path / "env").read_bytes() == (tmp_path / "expected-env").read_bytes()
    assert (tmp_path / "data").read_text() == "data"


def test_update_restores_old_tree_when_service_start_fails(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function, "start")

    assert result.returncode != 0
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    assert (active / "version").read_text() == "old"
    assert (tmp_path / "env").read_bytes() == (tmp_path / "expected-env").read_bytes()
    assert (tmp_path / "data").read_text() == "data"


def test_config_backup_failure_leaves_active_installation_untouched(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function, "configbackup")

    assert result.returncode != 0
    assert (tmp_path / "opt/hammerhead-karoo-mcp/version").read_text() == "old"
    assert (tmp_path / "env").read_bytes() == (tmp_path / "expected-env").read_bytes()
    assert (tmp_path / "uv-directories").read_text().splitlines() == [str(tmp_path)]
    assert "failure=configbackup" in (tmp_path / "config-reads").read_text()
    assert not backups(tmp_path)


def test_successful_update_removes_temporary_config_backup(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    result = run_update(tmp_path, function)

    assert result.returncode == 0, result.stderr
    assert not backups(tmp_path)
    assert (tmp_path / "env").read_bytes() == (tmp_path / "expected-env").read_bytes()


def test_failed_backup_preserves_stale_recovery_copy(tmp_path: Path, monkeypatch) -> None:
    function = load_update_function(tmp_path, monkeypatch)
    stale_backup = tmp_path / "opt/hammerhead-karoo-mcp.env.update-backup"
    other_stale_backup = tmp_path / "opt/hammerhead-karoo-mcp.env.update-backup.legacy"

    result = run_update(tmp_path, function, "configbackup", "stale-backup")

    assert result.returncode != 0
    assert stale_backup.read_text() == "only-recovery-copy"
    assert other_stale_backup.read_text() == "legacy-recovery-copy"
