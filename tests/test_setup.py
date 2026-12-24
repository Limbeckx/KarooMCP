from __future__ import annotations

import os
import stat
import subprocess
import tomllib
from io import StringIO
from pathlib import Path

import pytest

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
    assert next(line for line in env_path.read_text().splitlines() if line.startswith("export HAMMERHEAD_MCP_API_KEY=")) == old_key


def test_reconfigure_with_same_credentials_preserves_account_state(tmp_path: Path) -> None:
    env_path = tmp_path / "service.env"
    data_dir = tmp_path / "state"
    environ = {"HAMMERHEAD_CLIENT_ID": "same-client", "HAMMERHEAD_CLIENT_SECRET": "same-secret"}
    argv = ["--non-interactive", "--ip", "192.0.2.25", "--env-file", str(env_path), "--data-dir", str(data_dir)]
    run_setup(argv, environ=environ, detector=lambda: "192.0.2.25", stdout=StringIO())
    tokens = data_dir / "tokens.json"
    receipts = data_dir / "create-receipts.json"
    tokens.write_text('{"access_token":"current-account-token"}')
    receipts.write_text('{"receipt":{"id":"current-account-workout"}}')

    run_setup(argv, environ=environ, detector=lambda: "192.0.2.25", stdout=StringIO())

    assert tokens.read_text() == '{"access_token":"current-account-token"}'
    assert receipts.read_text() == '{"receipt":{"id":"current-account-workout"}}'


def _reconfigure_script(tmp_path: Path) -> str:
    install = (Path(__file__).parents[1] / "install/hammerhead-karoo-mcp-install.sh").read_text()
    start = install.index("cat <<'EOF' >/usr/local/sbin/hammerhead-karoo-mcp-reconfigure")
    body = install.index("#!/bin/sh", start)
    end = install.index("\nEOF", body)
    script = install[body:end].replace("/opt/hammerhead-karoo-mcp/.venv/bin/hammerhead-karoo-mcp-setup", str(tmp_path / "setup"))
    script = script.replace("/etc/hammerhead-karoo-mcp.env", str(tmp_path / "service.env"))
    script = script.replace("/var/lib/hammerhead-karoo-mcp", str(tmp_path / "state"))
    path = tmp_path / "reconfigure"
    path.write_text(script + "\n")
    path.chmod(0o755)
    return str(path)


def test_reconfigure_stops_old_service_before_setup_and_restarts_after_failure(tmp_path: Path) -> None:
    script = _reconfigure_script(tmp_path)
    log = tmp_path / "calls"
    (tmp_path / "setup").write_text(f"#!/bin/sh\nprintf 'setup\\n' >>'{log}'\nexit 1\n")
    (tmp_path / "setup").chmod(0o755)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "rc-service").write_text(f"#!/bin/sh\nprintf 'service-%s\\n' \"$2\" >>'{log}'\n")
    (bin_dir / "rc-service").chmod(0o755)
    (bin_dir / "chown").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "chmod").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "chown").chmod(0o755)
    (bin_dir / "chmod").chmod(0o755)
    (bin_dir / "id").write_text("#!/bin/sh\nprintf '0\\n'\n")
    (bin_dir / "id").chmod(0o755)

    result = subprocess.run([script], env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}, capture_output=True, text=True)

    assert result.returncode != 0
    assert log.read_text().splitlines() == ["service-stop", "setup", "service-start"]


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
    original_unlink = Path.unlink

    def fail_receipt_cleanup(path: Path, *args: object, **kwargs: object) -> None:
        if path.name == "create-receipts.json":
            raise OSError("simulated receipt cleanup failure")
        original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_receipt_cleanup)
    with pytest.raises(OSError, match="simulated receipt cleanup failure"):
        run_setup(argv, environ={"HAMMERHEAD_CLIENT_ID": "new-client", "HAMMERHEAD_CLIENT_SECRET": "new-secret"}, detector=lambda: "192.0.2.25", stdout=StringIO())

    assert env_path.read_text() == previous_environment
    assert (data_dir / "tokens.json").read_bytes() == previous_tokens
    assert (data_dir / "create-receipts.json").read_bytes() == previous_receipts
