from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).parents[1]
PACKAGER = ROOT / "community-scripts" / "package.py"
TEMPLATES = ROOT / "community-scripts" / "templates"
TOKEN_RE = re.compile(r"@@[A-Z0-9_]+@@")


def emit(tmp_path: Path, *extra: str) -> Path:
    output = tmp_path / "DevScripts"
    subprocess.run(
        [
            sys.executable,
            str(PACKAGER),
            "--owner",
            "example-owner",
            "--repo",
            "karoo-server",
            "--test-url",
            "https://github.com/community-scripts/DevScripts/issues/9999",
            "--output",
            str(output),
            *extra,
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return output


def emitted_files(output: Path) -> list[Path]:
    return sorted(path for path in output.rglob("*") if path.is_file())


def test_packager_emits_exact_submission_tree_without_tokens(tmp_path: Path) -> None:
    output = emit(tmp_path, "--ref", "feature/alpine")
    relative = [path.relative_to(output).as_posix() for path in emitted_files(output)]
    assert relative == [
        "ct/hammerhead-karoo-mcp.sh",
        "install/hammerhead-karoo-mcp-install.sh",
        "json/hammerhead-karoo-mcp.json",
    ]
    combined = "\n".join(path.read_text() for path in emitted_files(output))
    assert not TOKEN_RE.search(combined)
    assert "example-owner/karoo-server" in combined
    assert 'var_testurl="${var_testurl:-https://github.com/community-scripts/DevScripts/issues/9999}"' in combined
    assert "https://codeload.github.com/example-owner/karoo-server/tar.gz/feature%2Falpine" in combined


def test_packager_supports_an_explicit_release_and_is_deterministic(tmp_path: Path) -> None:
    first = emit(tmp_path / "one", "--release", "v1.2.3")
    second = emit(tmp_path / "two", "--release", "v1.2.3")
    assert [p.relative_to(first) for p in emitted_files(first)] == [
        p.relative_to(second) for p in emitted_files(second)
    ]
    assert [p.read_bytes() for p in emitted_files(first)] == [p.read_bytes() for p in emitted_files(second)]
    install = (first / "install/hammerhead-karoo-mcp-install.sh").read_text()
    assert "https://codeload.github.com/example-owner/karoo-server/tar.gz/refs%2Ftags%2Fv1.2.3" in install


def test_packager_rejects_ambiguous_or_unsafe_inputs(tmp_path: Path) -> None:
    valid_test_url = ("--test-url", "https://github.com/community-scripts/DevScripts/issues/9999")
    for args in (
        ("--owner", "owner", "--repo", "repo"),
        ("--owner", "bad/owner", "--repo", "repo", *valid_test_url),
        ("--owner", "owner", "--repo", "../repo", *valid_test_url),
        (
            "--owner",
            "owner",
            "--repo",
            "repo",
            *valid_test_url,
            "--ref",
            "main",
            "--release",
            "v1",
        ),
        (
            "--owner",
            "owner",
            "--repo",
            "repo",
            "--test-url",
            "https://example.com/issues/1",
        ),
    ):
        result = subprocess.run(
            [sys.executable, str(PACKAGER), *args, "--output", str(tmp_path / "out")],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0


def test_emitted_shell_is_bash_syntax_valid(tmp_path: Path) -> None:
    output = emit(tmp_path)
    for script in (output / "ct").glob("*.sh"):
        subprocess.run(["bash", "-n", str(script)], check=True)
    for script in (output / "install").glob("*.sh"):
        subprocess.run(["bash", "-n", str(script)], check=True)


def test_metadata_is_valid_and_has_no_credential_app_vars(tmp_path: Path) -> None:
    output = emit(tmp_path)
    metadata = json.loads((output / "json/hammerhead-karoo-mcp.json").read_text())
    assert metadata["name"] == "Hammerhead Karoo MCP"
    assert metadata["slug"] == "hammerhead-karoo-mcp"
    assert metadata["type"] == "ct"
    assert metadata["updateable"] is True
    assert metadata["privileged"] is False
    assert metadata["interface_port"] == 3001
    assert metadata["repository"] == "https://github.com/example-owner/karoo-server"
    assert metadata["documentation"] == "https://github.com/example-owner/karoo-server"
    method = metadata["install_methods"][0]
    assert method["script"] == "ct/hammerhead-karoo-mcp.sh"
    assert method["config_path"] == "/etc/hammerhead-karoo-mcp.env"
    assert method["resources"]["os"] == "Alpine"
    assert method["resources"]["version"] == "3.24"
    assert "app_vars" not in metadata


def test_ct_uses_devscripts_alpine_unprivileged_conventions(tmp_path: Path) -> None:
    ct = (emit(tmp_path) / "ct/hammerhead-karoo-mcp.sh").read_text()
    assert ct.splitlines()[1] == '_CS_DEFAULT_URL="https://raw.githubusercontent.com/community-scripts/DevScripts/main"'
    assert 'var_os="${var_os:-alpine}"' in ct
    assert 'var_version="${var_version:-3.24}"' in ct
    assert 'var_unprivileged="${var_unprivileged:-1}"' in ct
    assert 'var_cpu="${var_cpu:-1}"' in ct
    assert 'var_ram="${var_ram:-512}"' in ct
    assert 'var_disk="${var_disk:-3}"' in ct
    assert 'export var_client_id="${var_client_id:-}"' in ct
    assert 'export var_client_secret="${var_client_secret:-}"' in ct
    assert 'NSAPP="hammerhead-karoo-mcp"' in ct
    assert 'var_install="${NSAPP}-install"' in ct
    assert 'var_testurl="${var_testurl:-https://github.com/community-scripts/DevScripts/issues/9999}"' in ct
    assert "check_container_storage" in ct
    assert "check_container_resources" in ct
    assert "run_os_update" in ct
    assert "update_alpine()" in ct


def test_install_is_native_openrc_and_runs_as_non_root(tmp_path: Path) -> None:
    install = (emit(tmp_path) / "install/hammerhead-karoo-mcp-install.sh").read_text()
    assert "setup_alpine()" in install
    assert "run_os_setup" in install
    assert "setup_uv" in install
    assert "uv sync --frozen --no-dev" in install
    assert "hammerhead-karoo-mcp-setup" in install
    assert install.index("uv sync --frozen --no-dev") < install.index("hammerhead-karoo-mcp-setup")
    assert "#!/sbin/openrc-run" in install
    assert 'supervisor="supervise-daemon"' in install
    assert 'command_user="hammerhead-karoo-mcp:hammerhead-karoo-mcp"' in install
    assert 'command="/opt/hammerhead-karoo-mcp/.venv/bin/hammerhead-karoo-mcp"' in install
    assert 'export UV_PYTHON_INSTALL_DIR="/opt/hammerhead-karoo-mcp-python"' in install
    assert 'chown -R root:root /opt/hammerhead-karoo-mcp "$UV_PYTHON_INSTALL_DIR"' in install
    assert 'find /opt/hammerhead-karoo-mcp "$UV_PYTHON_INSTALL_DIR" -type f ! -perm /111 -exec chmod 0644 {} +' in install
    assert "start_pre()" in install
    assert "rc-update add hammerhead-karoo-mcp default" in install
    assert "rc-service hammerhead-karoo-mcp start" in install
    assert "systemctl" not in install
    assert "docker" not in install.lower()
    assert "pip install" not in install


def test_secrets_and_persistent_data_are_private_and_updates_preserve_both(tmp_path: Path) -> None:
    output = emit(tmp_path)
    install = (output / "install/hammerhead-karoo-mcp-install.sh").read_text()
    ct = (output / "ct/hammerhead-karoo-mcp.sh").read_text()
    assert "/etc/hammerhead-karoo-mcp.env" in install
    assert "chmod 0600 /etc/hammerhead-karoo-mcp.env" in install
    assert "chown root:root /etc/hammerhead-karoo-mcp.env" in install
    assert "chown -R hammerhead-karoo-mcp:hammerhead-karoo-mcp /opt/hammerhead-karoo-mcp" not in install
    assert "/var/lib/hammerhead-karoo-mcp" in install
    assert "chmod 0700 /var/lib/hammerhead-karoo-mcp" in install
    assert "--data-dir /var/lib/hammerhead-karoo-mcp" in install
    assert "/etc/hammerhead-karoo-mcp.env" not in re.findall(r"rm\s+-[^\n]+", ct)
    assert "/var/lib/hammerhead-karoo-mcp" not in re.findall(r"rm\s+-[^\n]+", ct)
    assert "rc-service hammerhead-karoo-mcp stop" in ct
    assert "rc-service hammerhead-karoo-mcp start" in ct
    assert "uv sync --frozen --no-dev --no-editable --python 3.12" in ct
    assert "for _ in $(seq 1 30)" in ct
    assert 'if [[ "$update_healthy" != "1" ]]' in ct
    assert 'rollback_update "Update failed health check"' in ct
    assert 'msg_error "$message; previous installation restored"' in ct
    update_body = ct.split("update_alpine() {", 1)[1].split("function update_script()", 1)[0]
    assert update_body.index('mv "$staging_dir" "$app_dir"') < update_body.index("uv sync")
    assert "create_backup" not in update_body
    assert "restore_backup" not in update_body
    assert not re.search(r"rm\s+-[^\n]*(/etc/hammerhead-karoo-mcp\.env|/var/lib/hammerhead-karoo-mcp)", update_body)
    assert 'cp -a "$config_file" "$config_backup"' in update_body
    assert 'cp -a "$config_backup" "$config_file"' in update_body


def test_install_detects_ip_before_setup_and_refreshes_openrc_url(tmp_path: Path) -> None:
    output = emit(tmp_path)
    install = (output / "install/hammerhead-karoo-mcp-install.sh").read_text()
    ct = (output / "ct/hammerhead-karoo-mcp.sh").read_text()
    detector = "ip -4 -o addr show dev eth0"
    setup_command = ".venv/bin/hammerhead-karoo-mcp-setup"
    assert detector in install
    assert install.index(detector) < install.index(setup_command)
    assert '--ip "$LXC_IP"' in install
    assert 'HAMMERHEAD_CLIENT_ID="${var_client_id:-}"' in install
    assert 'HAMMERHEAD_CLIENT_SECRET="${var_client_secret:-}"' in install
    assert '--non-interactive' in install
    assert 'HAMMERHEAD_PUBLIC_BASE_URL="http://${LXC_IP}:${HAMMERHEAD_PORT}"' in install
    assert "http://${LXC_IP}:3001/oauth/callback" in install
    assert "http://${LXC_IP}:3001/mcp" in install
    assert "http://${LXC_IP}:3001/health" in install
    assert "curl -fsS --connect-timeout 2 --max-time 3 http://127.0.0.1:3001/health" in install
    assert "http://${IP}:3001/oauth/callback" in ct
    assert "http://${IP}:3001/mcp" in ct
    assert "client_secret" not in "\n".join(
        line.lower() for line in install.splitlines() if "echo" in line or "msg_" in line
    )


def test_installer_creates_root_only_reconfiguration_command(tmp_path: Path) -> None:
    install = (emit(tmp_path) / "install/hammerhead-karoo-mcp-install.sh").read_text()
    assert "install -d -m 0755 /usr/local/sbin" in install
    assert install.index("install -d -m 0755 /usr/local/sbin") < install.index(">/usr/local/sbin/hammerhead-karoo-mcp-reconfigure")
    assert "/usr/local/sbin/hammerhead-karoo-mcp-reconfigure" in install
    assert '"$(id -u)" -ne 0' in install
    assert "hammerhead-karoo-mcp-setup" in install
    assert "chmod 0755 /usr/local/sbin/hammerhead-karoo-mcp-reconfigure" in install


def test_templates_and_output_contain_no_embedded_credentials(tmp_path: Path) -> None:
    output = emit(tmp_path)
    text = "\n".join(path.read_text() for path in emitted_files(output))
    forbidden = [
        "replace-me",
        "replace-with-at-least",
        "HAMME...Y",
        "sk-",
        "HAMMERHEAD_CLIENT_SECRET=example",
    ]
    for value in forbidden:
        assert value not in text
    assert "hammerhead-karoo-mcp-setup" in text


def test_shellcheck_when_available(tmp_path: Path) -> None:
    shellcheck = shutil.which("shellcheck")
    if shellcheck is None:
        pytest.skip("shellcheck is not installed")
    output = emit(tmp_path)
    subprocess.run(
        [shellcheck, "-x", "-e", "SC1090", *(str(p) for p in emitted_files(output) if p.suffix == ".sh")],
        check=True,
    )


def test_readme_documents_fork_test_workflow_and_callback_change() -> None:
    readme = (ROOT / "community-scripts/README.md").read_text()
    assert "community-scripts/DevScripts" in readme
    assert "COMMUNITY_SCRIPTS_URL=https://raw.githubusercontent.com/<YOUR_GITHUB_USER>/DevScripts/<YOUR_BRANCH>" in readme
    assert 'bash -c "$(curl -fsSL "$COMMUNITY_SCRIPTS_URL/ct/hammerhead-karoo-mcp.sh")"' in readme
    assert "var_client_id" in readme
    assert "var_client_secret" in readme
    assert "optional" in readme.lower()
    assert "http://<NEW_LXC_IP>:3001/oauth/callback" in readme
    assert "new Alpine LXC" in readme
    assert "static DHCP lease" in readme
    assert "developer dashboard" in readme
