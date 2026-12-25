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
from test_update_runtime import COMMIT


ROOT = Path(__file__).parents[1]
INSTALL_PATH = Path("install/hammerhead-karoo-mcp-install.sh")


def run_install(tmp_path: Path, rendered: bool, *render_args: str, revision: str = "") -> subprocess.CompletedProcess[str]:
    root = emit(tmp_path, *render_args) if rendered else ROOT
    script = (root / INSTALL_PATH).read_text()
    function = re.search(r"^setup_alpine\(\) \{.*?^\}(?=\n\nrun_os_setup$)", script, re.MULTILINE | re.DOTALL)
    assert function is not None
    fixture_paths = (
        "/opt/hammerhead-karoo-mcp", "/etc/init.d/hammerhead-karoo-mcp",
        "/etc/hammerhead-karoo-mcp.env", "/var/lib/hammerhead-karoo-mcp", "/usr/local/sbin",
    )
    rewritten = function.group(0)
    for path in fixture_paths:
        rewritten = rewritten.replace(path, f"{tmp_path}{path}")
    (tmp_path / "install-function.sh").write_text(rewritten)
    (tmp_path / "etc/init.d").mkdir(parents=True)
    fixture = tmp_path / "archive"
    fixture.mkdir()
    (fixture / "README.md").write_text("Fixture archive\n")
    (fixture / "README.md").chmod(0o600)
    (fixture / "native/openrc").mkdir(parents=True)
    for name in ("hammerhead-karoo-mcp", "hammerhead-karoo-mcp-reconfigure"):
        canonical = (ROOT / "native/openrc" / name).read_text()
        for path in fixture_paths:
            canonical = canonical.replace(path, f"{tmp_path}{path}")
        (fixture / "native/openrc" / name).write_text(canonical)
    harness = tmp_path / "run-install.sh"
    harness.write_text(r'''#!/usr/bin/env bash
set -Eeo pipefail
trap 'printf "ERR_TRAP line=%s command=%s\n" "$LINENO" "$BASH_COMMAND" >&2' ERR
STD=""
INFO="" YW="" CL="" BGN=""
var_client_id=test-client var_client_secret=test-secret
apk() { :; }
addgroup() { :; }
adduser() { :; }
msg_info() { :; }
msg_ok() { :; }
msg_error() { printf '%s\n' "$*" >&2; }
setup_uv() {
  mkdir -p "$UV_PYTHON_INSTALL_DIR/bin"
  printf '#!/bin/sh\nexit 0\n' >"$UV_PYTHON_INSTALL_DIR/bin/python3.12"
  chmod 0100 "$UV_PYTHON_INSTALL_DIR/bin/python3.12"
}
uv() {
  mkdir -p .venv/bin
  printf '#!/bin/sh\nexit 0\n' >.venv/bin/hammerhead-karoo-mcp
  cat >.venv/bin/hammerhead-karoo-mcp-setup <<'EOF'
#!/bin/sh
printf "export HAMMERHEAD_PORT=3001\n" >"$FIXTURE_ROOT/etc/hammerhead-karoo-mcp.env"
EOF
  chmod 0010 .venv/bin/hammerhead-karoo-mcp
  chmod 0700 .venv/bin/hammerhead-karoo-mcp-setup
  chmod 0700 .venv
}
install() {
  if [[ $* == *' -o '* ]]; then
    command install -d -m 0700 "${!#}"
  else
    command install "$@"
  fi
}
chown() { printf '%s\n' "$*" >>"$FIXTURE_ROOT/chown-calls"; }
ip() { printf '2: eth0 inet 192.0.2.14/24 scope global eth0\n'; }
rc-service() { :; }
rc-update() { :; }
curl() {
  if [[ ${!#} == https://api.github.com/repos/*/commits/* ]]; then
    printf '%s\n' "${!#}" >>"$FIXTURE_ROOT/source-calls"
    [[ $* == *'Accept: application/vnd.github.sha'* ]] || return 22
    printf '%s\n' "$RESOLVED_REVISION"
  elif [[ ${!#} == https://codeload.github.com/* ]]; then
    printf '%s\n' "${!#}" >>"$FIXTURE_ROOT/source-calls"
    tar -C "$FIXTURE_ROOT" -czf - archive
  elif [[ ${!#} == */health ]]; then
    return 0
  else
    printf 'Unexpected curl destination in install fixture: %s\n' "${!#}" >&2
    return 2
  fi
}
source "$FIXTURE_ROOT/install-function.sh"
setup_alpine
''')
    return subprocess.run(
        ["bash", str(harness)],
        cwd=tmp_path,
        env=dict(os.environ, FIXTURE_ROOT=str(tmp_path), RESOLVED_REVISION=COMMIT, var_karoo_revision=revision),
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize(
    ("rendered", "render_args", "repo", "api_ref"),
    [
        (False, (), "Limbeckx/KarooMCP", "main"),
        (True, ("--ref", "feature/alpine"), "example-owner/karoo-server", "feature%2Falpine"),
        (True, ("--release", "v1.2.3"), "example-owner/karoo-server", "refs%2Ftags%2Fv1.2.3"),
    ],
)
def test_install_resolves_source_ref_and_fetches_only_one_immutable_archive(tmp_path: Path, rendered: bool, render_args: tuple[str, ...], repo: str, api_ref: str) -> None:
    result = run_install(tmp_path, rendered, *render_args)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "source-calls").read_text().splitlines() == [
        f"https://api.github.com/repos/{repo}/commits/{api_ref}",
        f"https://codeload.github.com/{repo}/tar.gz/{COMMIT}",
    ]


@pytest.mark.parametrize("sha", ["b25c87d7cb8d6a18a37fa12442b5f883f9e41741", COMMIT])
def test_install_explicit_commit_skips_api_lookup(tmp_path: Path, sha: str) -> None:
    result = run_install(tmp_path, False, revision=sha)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "source-calls").read_text().splitlines() == [f"https://codeload.github.com/Limbeckx/KarooMCP/tar.gz/{sha}"]


def test_rendered_full_commit_skips_api_lookup(tmp_path: Path) -> None:
    result = run_install(tmp_path, True, "--ref", COMMIT)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "source-calls").read_text().splitlines() == [f"https://codeload.github.com/example-owner/karoo-server/tar.gz/{COMMIT}"]


@pytest.mark.parametrize("rendered", [False, True])
def test_fresh_install_normalizes_runtime_modes_for_an_unprivileged_service(tmp_path: Path, rendered: bool) -> None:
    result = run_install(tmp_path, rendered)
    assert result.returncode == 0, result.stderr
    app = tmp_path / "opt/hammerhead-karoo-mcp"
    python = tmp_path / "opt/hammerhead-karoo-mcp-python"
    assert stat.S_IMODE((app / "README.md").stat().st_mode) == 0o644
    assert stat.S_IMODE((app / ".venv").stat().st_mode) == 0o755
    for executable in (app / ".venv/bin/hammerhead-karoo-mcp", app / ".venv/bin/hammerhead-karoo-mcp-setup", python / "bin/python3.12"):
        assert stat.S_IMODE(executable.stat().st_mode) == 0o755
    assert f"root:root {app} {python}" in (tmp_path / "chown-calls").read_text()
    assert (tmp_path / "etc/init.d/hammerhead-karoo-mcp").read_bytes() == (
        tmp_path / "archive/native/openrc/hammerhead-karoo-mcp"
    ).read_bytes()
    assert (tmp_path / "usr/local/sbin/hammerhead-karoo-mcp-reconfigure").read_bytes() == (
        tmp_path / "archive/native/openrc/hammerhead-karoo-mcp-reconfigure"
    ).read_bytes()
    assert stat.S_IMODE((tmp_path / "var/lib/hammerhead-karoo-mcp").stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / "etc/hammerhead-karoo-mcp.env").stat().st_mode) == 0o600


@pytest.mark.parametrize("rendered", [False, True])
@pytest.mark.parametrize(
    ("auto", "configured_url", "expected_url", "uses_eth0"),
    [
        ("0", "http://192.0.2.22:4321", "http://192.0.2.22:4321", False),
        ("1", "https://karoo.example.test", "http://192.0.2.99:4321", True),
        (None, "https://karoo.example.test", "https://karoo.example.test", False),
        (None, "http://karoo.example.test:4321", "http://karoo.example.test:4321", False),
        (None, "http://192.0.2.22:8443", "http://192.0.2.22:8443", False),
        (None, "http://192.0.2.22:4321", "http://192.0.2.99:4321", True),
    ],
)
def test_generated_openrc_hook_respects_explicit_url_policy(
    tmp_path: Path, rendered: bool, auto: str | None, configured_url: str, expected_url: str, uses_eth0: bool,
) -> None:
    installed = run_install(tmp_path, rendered)
    assert installed.returncode == 0, installed.stderr
    unit = tmp_path / "etc/init.d/hammerhead-karoo-mcp"
    config = tmp_path / "etc/hammerhead-karoo-mcp.env"
    config.write_text(
        f"export HAMMERHEAD_PUBLIC_BASE_URL='{configured_url}'\nHAMMERHEAD_PORT=4321\n"
        + (f"HAMMERHEAD_PUBLIC_BASE_URL_AUTO={auto}\n" if auto is not None else "")
    )
    result = subprocess.run(
        [
            "sh", "-c",
            'set -eu; unset HAMMERHEAD_PUBLIC_BASE_URL_AUTO; probe_log="$2/ip-calls"; '
            'eerror() { printf "%s\\n" "$*" >&2; }; '
            'ip() { printf "%s\\n" "$*" >"$probe_log"; '
            'printf "2: eth0 inet 192.0.2.99/24 scope global eth0\\n"; }; '
            '. "$1"; start_pre; printf "%s\\n" "$HAMMERHEAD_PUBLIC_BASE_URL"',
            "sh", str(unit), str(tmp_path),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected_url + "\n"
    assert (tmp_path / "ip-calls").exists() == uses_eth0


def prepare_reconfigure(tmp_path: Path, rendered: bool) -> tuple[Path, Path, dict[str, str]]:
    installed = run_install(tmp_path, rendered)
    assert installed.returncode == 0, installed.stderr
    command_bin = tmp_path / "doubles"
    command_bin.mkdir()
    setup = tmp_path / "opt/hammerhead-karoo-mcp/.venv/bin/hammerhead-karoo-mcp-setup"
    probe = tmp_path / "preflight-double.py"
    probe.write_text('''import os
import pwd
import sys
from pathlib import Path
from types import SimpleNamespace

identity_calls = []
service = SimpleNamespace(pw_name="hammerhead-karoo-mcp", pw_uid=os.getuid() + int(os.getenv("WRONG_OWNER", "0")), pw_gid=os.getgid())

def getpwnam(name):
    assert name == service.pw_name
    return service

real_access = os.access
def access(path, mode):
    assert identity_calls == [(service.pw_name, service.pw_gid), service.pw_gid, service.pw_uid]
    assert mode == os.R_OK | os.W_OK | os.X_OK
    (Path(os.environ["FIXTURE_ROOT"]) / "data-probe").write_text(os.fspath(path))
    return not os.getenv("DENY_ACCESS") and real_access(path, mode)

pwd.getpwnam = getpwnam
os.initgroups = lambda *args: identity_calls.append(args)
os.setgid = os.setuid = identity_calls.append
os.access = access
assert sys.argv[1:3] == ["-I", "-"]
sys.argv = sys.argv[2:]
exec(compile(sys.stdin.read(), "<fixture-preflight>", "exec"))
''')
    for path, script in (
        (command_bin / "id", "printf '0\\n'"),
        (command_bin / "chown", ":"),
        (setup.with_name("python"), f'exec {shlex.quote(sys.executable)} -I {shlex.quote(str(probe))} "$@"'),
        (command_bin / "rc-service", 'printf "%s\\n" "$2" >>"$FIXTURE_ROOT/helper-calls"'),
        (setup, 'printf "setup\\n" >>"$FIXTURE_ROOT/helper-calls"\n'
                'printf "%s\\n" "$@" >"$FIXTURE_ROOT/setup-args"\n'
                'printf "%s\\n" "${HAMMERHEAD_DATA_DIR:-}" >"$FIXTURE_ROOT/setup-data-dir"\n'
                'exit "$SETUP_RC"'),
    ):
        path.write_text(f"#!/bin/sh\n{script}\n")
        path.chmod(0o755)
    config = tmp_path / "etc/hammerhead-karoo-mcp.env"
    prepared = tmp_path / "private Karoo state's directory"
    prepared.mkdir(mode=0o700)
    config.write_text(f"HAMMERHEAD_PORT=4321\nHAMMERHEAD_DATA_DIR={shlex.quote(str(prepared))}\n")
    helper = tmp_path / "usr/local/sbin/hammerhead-karoo-mcp-reconfigure"
    env = dict(os.environ, PATH=f"{command_bin}:{os.environ['PATH']}", FIXTURE_ROOT=str(tmp_path), SETUP_RC="0")
    for key in ("HAMMERHEAD_DATA_DIR", "HAMMERHEAD_SETUP_ENV_FILE", "DENY_ACCESS", "WRONG_OWNER"):
        env.pop(key, None)
    return helper, config, env


@pytest.mark.parametrize("rendered", [False, True])
@pytest.mark.parametrize(
    ("setup_returncode", "expected_calls"),
    [(0, ["stop", "setup", "start"]), (2, ["stop", "setup", "start"]), (3, ["stop", "setup"])],
)
def test_generated_helper_preserves_settings_and_restarts_after_setup(tmp_path: Path, rendered: bool, setup_returncode: int, expected_calls: list[str]) -> None:
    helper, config, env = prepare_reconfigure(tmp_path, rendered)
    env["SETUP_RC"] = str(setup_returncode)
    config.write_text(
        f"HAMMERHEAD_PORT=4321\nHAMMERHEAD_DATA_DIR={shlex.quote(str(tmp_path))}"
        r"/private\ Karoo\ state\'s\ directory" "\n"
    )
    result = subprocess.run(
        ["sh", str(helper), "--public-base-url", "https://karoo.example.test"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == setup_returncode, result.stderr
    assert (tmp_path / "setup-args").read_text().splitlines() == [
        "--env-file", str(config), "--env-format", "shell", "--public-base-url", "https://karoo.example.test",
    ]
    assert (tmp_path / "helper-calls").read_text().splitlines() == expected_calls
    assert (tmp_path / "data-probe").read_text() == str(tmp_path / "private Karoo state's directory")
    assert (tmp_path / "setup-data-dir").read_text() == (tmp_path / "data-probe").read_text() + "\n"


@pytest.mark.parametrize("rendered", [False, True])
@pytest.mark.parametrize(
    "source", ["cli", "equals", "duplicate", "environment", "relative", "symlink", "runtime", "mode", "owner", "access"],
)
def test_generated_helper_rejects_unprepared_data_dir_before_mutation(tmp_path: Path, rendered: bool, source: str) -> None:
    helper, config, env = prepare_reconfigure(tmp_path, rendered)
    prepared = tmp_path / "private Karoo state's directory"
    missing = tmp_path / "missing"
    args = []
    if source == "cli":
        args = ["--data-dir", str(missing)]
    elif source == "equals":
        args = [f"--data-dir={missing}"]
    elif source == "duplicate":
        args = ["--data-dir", str(prepared), f"--data-d={missing}"]
    elif source == "environment":
        env["HAMMERHEAD_DATA_DIR"] = str(missing)
    elif source == "relative":
        config.write_text("HAMMERHEAD_DATA_DIR=relative\n")
    elif source == "symlink":
        alias = tmp_path / "state-alias"
        alias.symlink_to(prepared)
        args = ["--data-dir", str(alias)]
    elif source == "runtime":
        in_runtime = tmp_path / "opt/hammerhead-karoo-mcp.new/state"
        in_runtime.mkdir(parents=True, mode=0o700)
        args = ["--data-dir", str(in_runtime)]
    elif source == "mode":
        prepared.chmod(0o755)
    elif source == "owner":
        env["WRONG_OWNER"] = "1"
    else:
        env["DENY_ACCESS"] = "1"
    original_config = config.read_bytes()

    result = subprocess.run(["sh", str(helper), *args], env=env, capture_output=True, text=True)

    assert not (tmp_path / "helper-calls").exists()
    assert result.returncode != 0
    assert "HAMMERHEAD_DATA_DIR" in result.stderr
    assert config.read_bytes() == original_config
    assert not missing.exists()


def test_generated_helper_accepts_the_effective_cli_path(tmp_path: Path) -> None:
    helper, config, env = prepare_reconfigure(tmp_path, rendered=True)
    other = tmp_path / "different data directory"
    other.mkdir(mode=0o700)
    env["HAMMERHEAD_DATA_DIR"] = str(tmp_path / "missing")
    env["HAMMERHEAD_SETUP_ENV_FILE"] = str(tmp_path / "other.env")
    args = [f"--data-dir={env['HAMMERHEAD_DATA_DIR']}", "--data-d", str(other)]

    result = subprocess.run(["sh", str(helper), *args], env=env, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "data-probe").read_text() == str(other)
    assert (tmp_path / "setup-data-dir").read_text() == f"{other}\n"
    assert (tmp_path / "setup-args").read_text().splitlines() == ["--env-file", str(config), "--env-format", "shell", *args]
    assert (tmp_path / "helper-calls").read_text().splitlines() == ["stop", "setup", "start"]


def test_generated_helper_cannot_be_redirected_to_a_different_env_file(tmp_path: Path) -> None:
    helper, config, env = prepare_reconfigure(tmp_path, rendered=True)
    other = tmp_path / "other.env"
    other.write_bytes(config.read_bytes())

    result = subprocess.run(
        ["sh", str(helper), "--env-file", str(config), f"--env-fi={other}"], env=env, capture_output=True, text=True,
    )

    assert not (tmp_path / "helper-calls").exists()
    assert result.returncode != 0
    assert "--env-file" in result.stderr


@pytest.mark.parametrize("rendered", [False, True])
@pytest.mark.parametrize("args", [
    pytest.param(["--env-format", "dotenv"], id="explicit"),
    pytest.param(["--env-for=dotenv", "--env-format", "shell"], id="abbreviated-and-overwritten"),
])
def test_generated_helper_rejects_other_env_format_before_stopping(tmp_path: Path, rendered: bool, args: list[str]) -> None:
    helper, config, env = prepare_reconfigure(tmp_path, rendered)
    original_config = config.read_bytes()

    result = subprocess.run(["sh", str(helper), *args], env=env, capture_output=True, text=True)

    assert result.returncode != 0
    assert "--env-format" in result.stderr
    assert not (tmp_path / "helper-calls").exists()
    assert config.read_bytes() == original_config


@pytest.mark.parametrize("rendered", [False, True])
@pytest.mark.parametrize(("key", "error"), [
    pytest.param(r"s\h\o\r\t\-\f\i\x\t\u\r\e", "at least 16 characters", id="short-after-unescaping"),
    pytest.param('"${FIXTURE_MCP_KEY_NOT_FROM_THE_FILE}"', "shell value", id="dynamic"),
])
def test_generated_helper_rejects_invalid_shell_key_before_stopping(
    tmp_path: Path, rendered: bool, key: str, error: str,
) -> None:
    helper, config, env = prepare_reconfigure(tmp_path, rendered)
    original_config = config.read_bytes() + f"HAMMERHEAD_MCP_API_KEY={key}\n".encode()
    config.write_bytes(original_config)

    result = subprocess.run(["sh", str(helper)], env=env, capture_output=True, text=True)

    assert result.returncode != 0
    assert "HAMMERHEAD_MCP_API_KEY" in result.stderr and error in result.stderr
    assert not (tmp_path / "helper-calls").exists()
    assert config.read_bytes() == original_config
