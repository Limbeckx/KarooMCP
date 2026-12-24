from __future__ import annotations

import os
import shlex
import stat
import subprocess
import tomllib
from io import StringIO
from pathlib import Path

import pytest

from hammerhead_karoo_mcp import setup as karoo_setup
from hammerhead_karoo_mcp.setup import SetupError, detect_primary_ipv4, run_setup, write_environment


def test_detect_primary_ipv4_uses_route_source() -> None:
    calls: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "1.1.1.1 via 192.168.1.1 dev eth0 src 192.168.1.42 uid 0\n", "")

    assert detect_primary_ipv4(run=run) == "192.168.1.42"
    assert calls == [["ip", "-4", "route", "get", "1.1.1.1"]]


def test_detect_primary_ipv4_falls_back_to_first_global_address() -> None:
    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if command[:4] == ["ip", "-4", "route", "get"]:
            return subprocess.CompletedProcess(command, 1, "", "unreachable")
        return subprocess.CompletedProcess(
            command,
            0,
            "2: eth0    inet 10.0.0.8/24 brd 10.0.0.255 scope global eth0\n",
            "",
        )

    assert detect_primary_ipv4(run=run) == "10.0.0.8"


def test_detect_primary_ipv4_has_useful_failure() -> None:
    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, "", "network unreachable")

    with pytest.raises(SetupError, match="non-loopback IPv4"):
        detect_primary_ipv4(run=run)


def test_environment_is_shell_sourceable_and_quotes_apostrophes(tmp_path: Path) -> None:
    path = tmp_path / "service.env"
    write_environment(
        path,
        client_id="client's id",
        client_secret="secret's value",
        public_base_url="http://192.168.1.42:3001",
        host="0.0.0.0",
        port=3001,
        data_dir=tmp_path / "data with apostrophe's",
        key_factory=lambda: "a" * 64,
    )

    command = (
        f"set -a; . {path}; set +a; "
        "printf '%s\\0%s\\0%s' \"$HAMMERHEAD_CLIENT_ID\" "
        "\"$HAMMERHEAD_CLIENT_SECRET\" \"$HAMMERHEAD_DATA_DIR\""
    )
    result = subprocess.run(["bash", "-c", command], capture_output=True, check=True)
    assert result.stdout.split(b"\0") == [
        b"client's id",
        b"secret's value",
        os.fsencode(tmp_path / "data with apostrophe's"),
    ]


@pytest.mark.parametrize("value", ["bad\nvalue", "bad\rvalue", "bad\0value"])
def test_environment_rejects_multiline_values(tmp_path: Path, value: str) -> None:
    with pytest.raises(SetupError, match="single line"):
        write_environment(
            tmp_path / "service.env",
            client_id=value,
            client_secret="secret",
            public_base_url="http://192.168.1.42:3001",
            host="0.0.0.0",
            port=3001,
            data_dir=tmp_path / "data",
            key_factory=lambda: "b" * 64,
        )


def test_environment_write_is_atomic_private_and_preserves_api_key(tmp_path: Path) -> None:
    path = tmp_path / "service.env"
    first_key = "c" * 64
    write_environment(
        path,
        client_id="first",
        client_secret="first-secret",
        public_base_url="http://192.168.1.42:3001",
        host="0.0.0.0",
        port=3001,
        data_dir=tmp_path / "data",
        key_factory=lambda: first_key,
    )
    write_environment(
        path,
        client_id="second",
        client_secret="second-secret",
        public_base_url="http://192.168.1.43:3002",
        host="127.0.0.1",
        port=3002,
        data_dir=tmp_path / "other",
        key_factory=lambda: pytest.fail("must preserve the existing MCP API key"),
    )

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert f"HAMMERHEAD_MCP_API_KEY={first_key!r}" in path.read_text()
    assert not list(tmp_path.glob(f".{path.name}.*"))


@pytest.mark.parametrize(("assignment", "expected"), [
    pytest.param("key#chars-are-literal-1234", "key#chars-are-literal-1234", id="literal-hash"),
    pytest.param('"key#chars-are-literal-1234" # keep this key', "key#chars-are-literal-1234", id="quoted"),
    pytest.param(r"fixture\folder\key#literal  # keep this key", r"fixture\folder\key#literal", id="backslashes"),
])
def test_environment_preserves_plain_dotenv_api_key(tmp_path: Path, assignment: str, expected: str) -> None:
    path = tmp_path / "service.env"
    path.write_text(f"HAMMERHEAD_MCP_API_KEY={assignment}\n")
    value = write_environment(
        path,
        client_id="client", client_secret="client-secret",
        public_base_url="http://192.0.2.25:3001", host="0.0.0.0", port=3001,
        data_dir=tmp_path / "data",
        key_factory=lambda: pytest.fail("must preserve the existing dotenv key"),
    )
    assert value == expected
    assert f"export HAMMERHEAD_MCP_API_KEY='{expected}'" in path.read_text()


@pytest.mark.parametrize("key_lines", [
    "export HAMMERHEAD_MCP_API_KEY='too-short'\n",
    "HAMMERHEAD_MCP_API_KEY=valid-fixture-key-1\nexport HAMMERHEAD_MCP_API_KEY=valid-fixture-key-2\n",
    "HAMMERHEAD_MCP_API_KEY='unterminated\n",
    "HAMMERHEAD_MCP_API_KEY='valid-fixture-key-1' trailing text\n",
    "HAMMERHEAD_MCP_API_KEY= # no key in this assignment\n",
], ids=["too-short", "duplicate", "malformed", "quoted-trailing-text", "comment-only"])
def test_setup_refuses_invalid_existing_api_key(tmp_path: Path, key_lines: str) -> None:
    path = tmp_path / "service.env"
    path.write_text(key_lines)
    with pytest.raises(SetupError, match="HAMMERHEAD_MCP_API_KEY"):
        run_setup(
            ["--non-interactive", "--ip", "192.0.2.25", "--env-file", str(path), "--data-dir", str(tmp_path / "data")],
            environ={"HAMMERHEAD_CLIENT_ID": "client", "HAMMERHEAD_CLIENT_SECRET": "client-secret"},
            stdout=StringIO(),
        )
    assert path.read_text() == key_lines


def test_interactive_setup_detects_ip_before_visible_id_and_hidden_secret_prompts(tmp_path: Path) -> None:
    events: list[str] = []
    stdout = StringIO()
    env_path = tmp_path / "service.env"

    def detector() -> str:
        events.append("detect")
        return "10.20.30.40"

    def prompt(text: str) -> str:
        events.append(f"input:{text}")
        return "visible-client-id"

    def hidden_prompt(text: str) -> str:
        events.append(f"getpass:{text}")
        return "hidden-client-secret"

    assert run_setup(
        ["--env-file", str(env_path), "--data-dir", str(tmp_path / "data")],
        environ={},
        detector=detector,
        input_func=prompt,
        getpass_func=hidden_prompt,
        stdout=stdout,
    ) == 0

    assert events[0] == "detect"
    assert events[1].startswith("input:Hammerhead client ID")
    assert events[2].startswith("getpass:Hammerhead client secret")
    output = stdout.getvalue()
    assert "visible-client-id" not in output
    assert "hidden-client-secret" not in output
    assert "http://10.20.30.40:3001/oauth/callback" in output
    assert "http://10.20.30.40:3001/mcp" in output
    assert "http://10.20.30.40:3001/health" in output
    assert "must" in output.lower() and "developer dashboard" in output.lower()


def test_noninteractive_setup_uses_environment_without_prompting(tmp_path: Path) -> None:
    stdout = StringIO()
    env_path = tmp_path / "configured.env"

    def no_prompt(prompt: str) -> str:
        pytest.fail(f"unexpected prompt: {prompt}")

    result = run_setup(
        [
            "--non-interactive",
            "--ip",
            "192.0.2.25",
            "--env-file",
            str(env_path),
            "--data-dir",
            str(tmp_path / "state"),
            "--port",
            "4321",
        ],
        environ={
            "HAMMERHEAD_CLIENT_ID": "env-client",
            "HAMMERHEAD_CLIENT_SECRET": "env-secret",
        },
        detector=lambda: pytest.fail("explicit IP must skip detection"),
        input_func=no_prompt,
        getpass_func=no_prompt,
        stdout=stdout,
    )

    assert result == 0
    text = env_path.read_text()
    assert "HAMMERHEAD_PUBLIC_BASE_URL='http://192.0.2.25:4321'" in text
    assert "HAMMERHEAD_PORT='4321'" in text
    assert "env-secret" not in stdout.getvalue()


def test_reconfigure_preserves_legacy_explicit_url_bind_and_data_dir(tmp_path: Path) -> None:
    path = tmp_path / "service.env"
    data_dir = tmp_path / "custom-state"
    path.write_text(
        f"HAMMERHEAD_PUBLIC_BASE_URL=https://karoo.example.net/bridge\n"
        f"HAMMERHEAD_HOST=127.0.0.1\nHAMMERHEAD_PORT=4321\nHAMMERHEAD_DATA_DIR={data_dir}\n"
    )
    stdout = StringIO()
    run_setup(
        ["--non-interactive", "--env-file", str(path)],
        environ={"HAMMERHEAD_CLIENT_ID": "client", "HAMMERHEAD_CLIENT_SECRET": "client-secret"},
        detector=lambda: pytest.fail("a configured explicit public URL needs no IPv4 probe"),
        stdout=stdout,
    )
    text = path.read_text()
    assert "HAMMERHEAD_PUBLIC_BASE_URL='https://karoo.example.net/bridge'" in text
    assert "HAMMERHEAD_PUBLIC_BASE_URL_AUTO='0'" in text
    assert "HAMMERHEAD_HOST='127.0.0.1'" in text
    assert "HAMMERHEAD_PORT='4321'" in text
    assert f"HAMMERHEAD_DATA_DIR='{data_dir}'" in text
    assert "https://karoo.example.net/bridge/oauth/callback" in stdout.getvalue()
    assert data_dir.is_dir()


def test_setup_does_not_replace_relative_dotenv_data_dir_with_host_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    path = tmp_path / ".env"
    path.write_text("HAMMERHEAD_DATA_DIR=./data\n")
    run_setup(
        ["--non-interactive", "--ip", "192.0.2.25", "--env-file", str(path)],
        environ={"HAMMERHEAD_CLIENT_ID": "client", "HAMMERHEAD_CLIENT_SECRET": "client-secret"},
        stdout=StringIO(),
    )
    assert "HAMMERHEAD_DATA_DIR='data'" in path.read_text()
    assert (tmp_path / "data").is_dir()


def test_legacy_automatic_url_follows_new_ip_without_resetting_port(tmp_path: Path) -> None:
    path = tmp_path / "service.env"
    path.write_text("HAMMERHEAD_PUBLIC_BASE_URL=http://192.0.2.25:4321\nHAMMERHEAD_PORT=4321\n")
    run_setup(
        ["--non-interactive", "--env-file", str(path), "--data-dir", str(tmp_path / "state")],
        environ={"HAMMERHEAD_CLIENT_ID": "client", "HAMMERHEAD_CLIENT_SECRET": "client-secret"},
        detector=lambda: "192.0.2.26",
        stdout=StringIO(),
    )
    assert "HAMMERHEAD_PUBLIC_BASE_URL='http://192.0.2.26:4321'" in path.read_text()
    assert "HAMMERHEAD_PUBLIC_BASE_URL_AUTO='1'" in path.read_text()


def test_public_url_mode_can_switch_between_fixed_ipv4_and_automatic(tmp_path: Path) -> None:
    path = tmp_path / "service.env"
    common = ["--non-interactive", "--env-file", str(path), "--data-dir", str(tmp_path / "state")]
    environ = {"HAMMERHEAD_CLIENT_ID": "client", "HAMMERHEAD_CLIENT_SECRET": "client-secret"}
    run_setup(
        [*common, "--public-base-url", "http://192.0.2.25:3001/"], environ=environ,
        detector=lambda: pytest.fail("an explicit IPv4 URL must not be redetected"), stdout=StringIO(),
    )
    run_setup(common, environ=environ, detector=lambda: pytest.fail("the fixed mode must persist"), stdout=StringIO())
    fixed = path.read_text()
    assert "HAMMERHEAD_PUBLIC_BASE_URL='http://192.0.2.25:3001'" in fixed
    assert "HAMMERHEAD_PUBLIC_BASE_URL_AUTO='0'" in fixed
    run_setup([*common, "--auto-public-base-url"], environ=environ, detector=lambda: "192.0.2.26", stdout=StringIO())
    dynamic = path.read_text()
    assert "HAMMERHEAD_PUBLIC_BASE_URL='http://192.0.2.26:3001'" in dynamic
    assert "HAMMERHEAD_PUBLIC_BASE_URL_AUTO='1'" in dynamic


def test_noninteractive_setup_fails_when_credentials_are_missing(tmp_path: Path) -> None:
    with pytest.raises(SetupError, match="non-interactive"):
        run_setup(
            ["--non-interactive", "--ip", "192.0.2.25", "--env-file", str(tmp_path / "x")],
            environ={},
            input_func=lambda _: pytest.fail("must not prompt"),
            getpass_func=lambda _: pytest.fail("must not prompt"),
        )


def test_project_exposes_setup_console_command() -> None:
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    assert project["project"]["scripts"]["hammerhead-karoo-mcp-setup"] == "hammerhead_karoo_mcp.setup:main"


def test_reconfigure_with_different_credentials_clears_old_account_state(tmp_path: Path) -> None:
    env_path = tmp_path / "service.env"
    data_dir = tmp_path / "state"
    common = {
        "argv": ["--non-interactive", "--ip", "192.0.2.25", "--env-file", str(env_path), "--data-dir", str(data_dir)],
        "detector": lambda: pytest.fail("explicit IP must skip detection"),
        "input_func": lambda _: pytest.fail("must not prompt"),
        "getpass_func": lambda _: pytest.fail("must not prompt"),
        "stdout": StringIO(),
    }
    run_setup(**common, environ={"HAMMERHEAD_CLIENT_ID": "old-client", "HAMMERHEAD_CLIENT_SECRET": "old-secret"})
    old_key = next(line for line in env_path.read_text().splitlines() if line.startswith("export HAMMERHEAD_MCP_API_KEY="))
    data_dir.mkdir(exist_ok=True)
    (data_dir / "tokens.json").write_text('{"access_token":"old-account-token"}')
    (data_dir / "create-receipts.json").write_text('{"receipt":{"id":"old-account-workout"}}')

    run_setup(**common, environ={"HAMMERHEAD_CLIENT_ID": "new-client", "HAMMERHEAD_CLIENT_SECRET": "new-secret"})

    assert not (data_dir / "tokens.json").exists()
    assert not (data_dir / "create-receipts.json").exists()
    assert not list(data_dir.glob(".account-backup-*"))
    assert next(line for line in env_path.read_text().splitlines() if line.startswith("export HAMMERHEAD_MCP_API_KEY=")) == old_key


@pytest.mark.parametrize("plain_dotenv", [False, True], ids=["generated-export", "plain-dotenv"])
def test_reconfigure_with_same_credentials_preserves_account_state(tmp_path: Path, plain_dotenv: bool) -> None:
    env_path = tmp_path / ".env"
    data_dir = tmp_path / "state"
    environ = {"HAMMERHEAD_CLIENT_ID": r"same\client", "HAMMERHEAD_CLIENT_SECRET": r"same\secret"}
    argv = ["--non-interactive", "--ip", "192.0.2.25", "--env-file", str(env_path), "--data-dir", str(data_dir)]
    if plain_dotenv:
        env_path.write_text(
            "".join(f"{name}={value}\n" for name, value in environ.items())
            + f"HAMMERHEAD_DATA_DIR={data_dir}\n"
        )
        data_dir.mkdir()
    else:
        run_setup(argv, environ=environ, detector=lambda: "192.0.2.25", stdout=StringIO())
    tokens = data_dir / "tokens.json"
    receipts = data_dir / "create-receipts.json"
    tokens.write_text('{"access_token":"current-account-token"}')
    receipts.write_text('{"receipt":{"id":"current-account-workout"}}')

    run_setup(argv, environ=environ, detector=lambda: "192.0.2.25", stdout=StringIO())

    assert tokens.read_text() == '{"access_token":"current-account-token"}'
    assert receipts.read_text() == '{"receipt":{"id":"current-account-workout"}}'


@pytest.mark.parametrize("prefix", ["", "export "], ids=["bare", "export"])
@pytest.mark.parametrize("explicit", [False, True], ids=["native-default", "explicit-shell"])
def test_reconfigure_preserves_shell_sourced_key_and_same_account_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prefix: str, explicit: bool,
) -> None:
    path = tmp_path / "service.env"
    data_dir = tmp_path / "private state's data"
    data_dir.mkdir()
    path.write_text(
        fr"{prefix}HAMMERHEAD_CLIENT_ID=fixture\ client" "\n"
        fr"{prefix}HAMMERHEAD_CLIENT_SECRET=fixture\'s\ secret" "\n"
        fr"{prefix}HAMMERHEAD_MCP_API_KEY=legacy\ fixture\\key#literal # keep this key" "\n"
        f"{prefix}HAMMERHEAD_DATA_DIR={shlex.quote(str(data_dir))}\n"
    )

    def sourced_values() -> list[str]:
        # Source only this static fixture and the shell-quoted output it produces.
        result = subprocess.run(
            ["sh", "-c", 'set -eu; set -a; . "$1"; set +a; '
             'printf "%s\\0%s\\0%s" "$HAMMERHEAD_CLIENT_ID" "$HAMMERHEAD_CLIENT_SECRET" "$HAMMERHEAD_MCP_API_KEY"',
             "sh", str(path)],
            env={}, capture_output=True, check=True,
        )
        return result.stdout.decode().split("\0")

    previous = sourced_values()
    assert previous == ["fixture client", "fixture's secret", r"legacy fixture\key#literal"]
    for name in ("tokens.json", "create-receipts.json"):
        (data_dir / name).write_bytes(b"{}")
    argv = ["--non-interactive", "--ip", "192.0.2.25", "--env-file", str(path), "--data-dir", str(data_dir)]
    if explicit:
        argv += ["--env-format", "shell"]
    else:
        monkeypatch.setattr(karoo_setup, "_NATIVE_ENV_FILE", path)
    assert run_setup(
        argv, environ={"HAMMERHEAD_CLIENT_ID": previous[0], "HAMMERHEAD_CLIENT_SECRET": previous[1]}, stdout=StringIO(),
    ) == 0

    assert sourced_values() == previous
    assert {file.name: file.read_bytes() for file in data_dir.iterdir()} == {
        "tokens.json": b"{}", "create-receipts.json": b"{}",
    }


def test_native_path_allows_explicit_dotenv_format(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "service.env"
    monkeypatch.setattr(karoo_setup, "_NATIVE_ENV_FILE", path)
    key = r"fixture\folder\key#literal"
    path.write_text(f"export HAMMERHEAD_MCP_API_KEY={key}\n")

    run_setup(
        ["--non-interactive", "--ip", "192.0.2.25", "--env-file", str(path),
         "--env-format", "dotenv", "--data-dir", str(tmp_path / "state")],
        environ={"HAMMERHEAD_CLIENT_ID": "fixture-client", "HAMMERHEAD_CLIENT_SECRET": "fixture-secret"}, stdout=StringIO(),
    )

    assert f"export HAMMERHEAD_MCP_API_KEY='{key}'" in path.read_text()


@pytest.mark.parametrize("invalid_line", [
    'HAMMERHEAD_MCP_API_KEY="${FIXTURE_MCP_KEY_NOT_FROM_THE_FILE}"\n',
    "HAMMERHEAD_MCP_API_KEY=fixture-legacy-key\\\n-continued\n",
    "unset HAMMERHEAD_CLIENT_SECRET\n",
], ids=["expansion", "continuation", "command"])
def test_shell_parse_error_leaves_configuration_and_account_state_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, invalid_line: str,
) -> None:
    path = tmp_path / "service.env"
    monkeypatch.setattr(karoo_setup, "_NATIVE_ENV_FILE", path)
    data_dir = tmp_path / "state"
    data_dir.mkdir()
    config = (
        "HAMMERHEAD_CLIENT_ID=old-fixture-client\n"
        "HAMMERHEAD_CLIENT_SECRET=old-fixture-secret\n"
        f"HAMMERHEAD_DATA_DIR={shlex.quote(str(data_dir))}\n{invalid_line}"
    )
    files = {path: config.encode(), data_dir / "tokens.json": b"{}", data_dir / "create-receipts.json": b"{}"}
    for file, content in files.items():
        file.write_bytes(content)

    with pytest.raises(SetupError, match="shell"):
        run_setup(
            ["--non-interactive", "--ip", "192.0.2.25", "--env-file", str(path), "--data-dir", str(data_dir)],
            environ={"HAMMERHEAD_CLIENT_ID": "new-fixture-client", "HAMMERHEAD_CLIENT_SECRET": "new-fixture-secret"},
            stdout=StringIO(),
        )

    assert {file: file.read_bytes() for file in files} == files


@pytest.mark.parametrize(
    "existing_config", [None, "legacy", "other-data-dir", "relative-data-dir"],
    ids=["missing-env", "legacy-env", "different-data-dir", "relative-data-dir"],
)
def test_setup_refuses_unattributed_state_without_changing_files(
    tmp_path: Path, existing_config: str | None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_path = tmp_path / "service.env"
    data_dir = tmp_path / "state"
    data_dir.mkdir(mode=0o700)
    files = {
        data_dir / "tokens.json": b'{"access_token":"previous-session"}',
        data_dir / "create-receipts.json": b'{"receipt":{"id":"previous-workout"}}',
    }
    for path, content in files.items():
        path.write_bytes(content)
    if existing_config == "legacy":
        env_path.write_text("HAMMERHEAD_CLIENT_ID=previous-client\n")
    elif existing_config == "relative-data-dir":
        monkeypatch.chdir(tmp_path)
        env_path.write_text(
            "HAMMERHEAD_CLIENT_ID=previous-client\nHAMMERHEAD_CLIENT_SECRET=previous-secret\n"
            "HAMMERHEAD_DATA_DIR=./state\n"
        )
    elif existing_config == "other-data-dir":
        write_environment(
            env_path,
            client_id="new-client",
            client_secret="new-secret",
            public_base_url="http://192.0.2.25:3001",
            host="0.0.0.0",
            port=3001,
            data_dir=tmp_path / "other-state",
        )
    previous_environment = env_path.read_bytes() if existing_config else None

    with pytest.raises(SetupError, match="ownership of existing account state"):
        run_setup(
            ["--non-interactive", "--ip", "192.0.2.25", "--env-file", str(env_path), "--data-dir", str(data_dir)],
            environ={"HAMMERHEAD_CLIENT_ID": "new-client", "HAMMERHEAD_CLIENT_SECRET": "new-secret"},
            stdout=StringIO(),
        )

    assert (env_path.read_bytes() if env_path.exists() else None) == previous_environment
    assert {path: path.read_bytes() for path in files} == files


def test_backup_cleanup_failure_after_complete_restore_is_not_incomplete_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_path = tmp_path / "service.env"
    data_dir = tmp_path / "state"
    argv = ["--non-interactive", "--ip", "192.0.2.25", "--env-file", str(env_path), "--data-dir", str(data_dir)]
    run_setup(argv, environ={"HAMMERHEAD_CLIENT_ID": "old-client", "HAMMERHEAD_CLIENT_SECRET": "old-secret"}, stdout=StringIO())
    previous_environment = env_path.read_bytes()
    (data_dir / "tokens.json").write_text('{"access_token":"old-account-token"}')
    (data_dir / "create-receipts.json").write_text('{"receipt":{"id":"old-account-workout"}}')

    def fail_after_publish(*args, **kwargs):
        write_environment(*args, **kwargs)
        raise OSError("simulated failure after config publication")

    monkeypatch.setattr(karoo_setup, "write_environment", fail_after_publish)
    original_unlink = Path.unlink

    def fail_cleanup(path: Path, *args, **kwargs):
        if path.name == "previous.env" and path.parent.name.startswith(".account-backup-"):
            raise OSError("simulated backup cleanup failure")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_cleanup)
    with pytest.raises(OSError, match="after config publication"):
        run_setup(argv, environ={"HAMMERHEAD_CLIENT_ID": "new-client", "HAMMERHEAD_CLIENT_SECRET": "new-secret"}, stdout=StringIO())
    assert env_path.read_bytes() == previous_environment
    assert (data_dir / "tokens.json").read_text() == '{"access_token":"old-account-token"}'
    assert (data_dir / "create-receipts.json").read_text() == '{"receipt":{"id":"old-account-workout"}}'
    [backup] = [path for path in data_dir.iterdir() if path.name.startswith(".account-backup-")]
    assert (backup / "previous.env").is_file()


def test_failed_state_cleanup_does_not_activate_new_credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_path = tmp_path / "service.env"
    data_dir = tmp_path / "state"
    argv = ["--non-interactive", "--ip", "192.0.2.25", "--env-file", str(env_path), "--data-dir", str(data_dir)]
    run_setup(argv, environ={"HAMMERHEAD_CLIENT_ID": "old-client", "HAMMERHEAD_CLIENT_SECRET": "old-secret"}, detector=lambda: "192.0.2.25", stdout=StringIO())
    previous_environment = env_path.read_text()
    previous_tokens = b'{"access_token":"old-account-token"}'
    previous_receipts = b'{"receipt":{"id":"old-account-workout"}}'
    (data_dir / "tokens.json").write_bytes(previous_tokens)
    (data_dir / "create-receipts.json").write_bytes(previous_receipts)
    original_replace = os.replace

    def fail_receipt_cleanup(source, target) -> None:
        if Path(source) == data_dir / "create-receipts.json":
            raise OSError("simulated receipt cleanup failure")
        original_replace(source, target)

    monkeypatch.setattr(os, "replace", fail_receipt_cleanup)
    with pytest.raises(OSError, match="simulated receipt cleanup failure"):
        run_setup(argv, environ={"HAMMERHEAD_CLIENT_ID": "new-client", "HAMMERHEAD_CLIENT_SECRET": "new-secret"}, detector=lambda: "192.0.2.25", stdout=StringIO())

    assert env_path.read_text() == previous_environment
    assert (data_dir / "tokens.json").read_bytes() == previous_tokens
    assert (data_dir / "create-receipts.json").read_bytes() == previous_receipts


def test_failed_environment_switch_restores_original_account_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_path = tmp_path / "service.env"
    data_dir = tmp_path / "state"
    argv = ["--non-interactive", "--ip", "192.0.2.25", "--env-file", str(env_path), "--data-dir", str(data_dir)]
    run_setup(argv, environ={"HAMMERHEAD_CLIENT_ID": "old-client", "HAMMERHEAD_CLIENT_SECRET": "old-secret"}, stdout=StringIO())
    env_bytes = env_path.read_bytes()
    tokens = data_dir / "tokens.json"
    receipts = data_dir / "create-receipts.json"
    for path in (tokens, receipts):
        path.write_text("{}")
        path.chmod(0o600)
    originals = {path: (path.stat(), path.read_bytes()) for path in (tokens, receipts)}

    def fail_after_publish(*args, **kwargs):
        write_environment(*args, **kwargs)
        raise OSError("simulated failure after config publication")

    monkeypatch.setattr(karoo_setup, "write_environment", fail_after_publish)
    with tokens.open("rb"), receipts.open("rb"), pytest.raises(OSError, match="after config publication"):
        run_setup(argv, environ={"HAMMERHEAD_CLIENT_ID": "new-client", "HAMMERHEAD_CLIENT_SECRET": "new-secret"}, stdout=StringIO())

    assert env_path.read_bytes() == env_bytes
    for path, (previous_stat, previous_bytes) in originals.items():
        current = path.stat()
        assert path.read_bytes() == previous_bytes
        assert (current.st_ino, current.st_uid, current.st_gid, current.st_mode) == (
            previous_stat.st_ino, previous_stat.st_uid, previous_stat.st_gid, previous_stat.st_mode,
        )
    assert set(data_dir.iterdir()) == {tokens, receipts}


def test_incomplete_rollback_has_distinct_cli_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> int:
        raise karoo_setup.AccountRollbackError("fixture recovery failure")

    monkeypatch.setattr(karoo_setup, "run_setup", fail)
    with pytest.raises(SystemExit) as error:
        karoo_setup.main()
    assert error.value.code == 3


def test_ordinary_setup_error_keeps_cli_exit_code_two(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> int:
        raise karoo_setup.SetupError("ordinary fixture failure")

    monkeypatch.setattr(karoo_setup, "run_setup", fail)
    with pytest.raises(SystemExit) as error:
        karoo_setup.main()
    assert error.value.code == 2


@pytest.mark.parametrize("restore_failure", ["environment", "receipts"])
def test_incomplete_rollback_keeps_private_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restore_failure: str,
) -> None:
    env_path = tmp_path / "service.env"
    data_dir = tmp_path / "state"
    argv = ["--non-interactive", "--ip", "192.0.2.25", "--env-file", str(env_path), "--data-dir", str(data_dir)]
    run_setup(argv, environ={"HAMMERHEAD_CLIENT_ID": "old-client", "HAMMERHEAD_CLIENT_SECRET": "old-secret"}, stdout=StringIO())
    previous_environment = env_path.read_bytes()
    originals = {
        "tokens.json": b'{"access_token":"old-account-token"}',
        "create-receipts.json": b'{"receipt":{"id":"old-account-workout"}}',
    }
    for name, content in originals.items():
        (data_dir / name).write_bytes(content)
    original_replace = os.replace
    snapshots_at_move = []
    attempted_restores = []

    def fail_restore(source, target) -> None:
        source, target = Path(source), Path(target)
        if source.parent == data_dir:
            snapshots_at_move.append((target.parent / "previous.env").is_file())
        restoring = None
        if target == env_path and source.read_bytes() == previous_environment:
            restoring = "environment"
        elif target == data_dir / "create-receipts.json":
            restoring = "receipts"
        elif target == data_dir / "tokens.json":
            restoring = "tokens"
        if restoring:
            attempted_restores.append(restoring)
            if restoring == restore_failure:
                raise OSError(f"simulated {restoring} restore failure")
        original_replace(source, target)

    def fail_after_publish(*args, **kwargs) -> None:
        write_environment(*args, **kwargs)
        raise OSError("simulated failure after config publication")

    monkeypatch.setattr(os, "replace", fail_restore)
    monkeypatch.setattr(karoo_setup, "write_environment", fail_after_publish)
    with pytest.raises(SetupError, match="preserve the private backup") as error:
        run_setup(argv, environ={"HAMMERHEAD_CLIENT_ID": "new-client", "HAMMERHEAD_CLIENT_SECRET": "new-secret"}, stdout=StringIO())

    if restore_failure == "environment":
        assert attempted_restores == ["environment"]
        assert b"HAMMERHEAD_CLIENT_ID='new-client'" in env_path.read_bytes()
    else:
        assert attempted_restores == ["environment", "receipts"]
        assert env_path.read_bytes() == previous_environment
    assert snapshots_at_move == [True, True]
    [backup] = data_dir.iterdir()
    assert str(backup) in str(error.value)
    assert stat.S_IMODE(backup.stat().st_mode) == 0o700
    snapshot = backup / "previous.env"
    assert stat.S_IMODE(snapshot.stat().st_mode) == 0o600
    assert snapshot.read_bytes() == previous_environment
    assert {name: (backup / name).read_bytes() for name in originals} == originals
