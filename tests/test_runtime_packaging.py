from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest


ROOT = Path(__file__).parents[1]


def copy_project(destination: Path) -> None:
    shutil.copytree(
        ROOT,
        destination,
        ignore=shutil.ignore_patterns(
            ".git", ".venv", ".pytest_cache", "__pycache__", "data", "build"
        ),
    )


def sync_project(project: Path, *extra: str) -> None:
    env = os.environ.copy()
    env["UV_PYTHON_INSTALL_DIR"] = str(project.parent / "python")
    subprocess.run(
        [
            "uv", "sync", "--frozen", "--no-dev", "--no-editable",
            "--python", "3.12", *extra,
        ],
        cwd=project,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )


def assert_runtime_works(project: Path) -> None:
    venv = project / ".venv"
    subprocess.run(
        [str(venv / "bin/python"), "-c", "import hammerhead_karoo_mcp"],
        cwd=project,
        check=True,
        capture_output=True,
        text=True,
    )
    result = subprocess.run(
        [str(venv / "bin/hammerhead-karoo-mcp-setup"), "--help"],
        cwd=project,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "Configure Hammerhead Karoo MCP securely" in result.stdout


def test_native_install_works_at_its_final_path(tmp_path: Path) -> None:
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    copy_project(active)
    sync_project(active)

    assert_runtime_works(active)


def test_installed_console_command_serves_health_and_protects_mcp(tmp_path: Path) -> None:
    active = tmp_path / "opt/hammerhead-karoo-mcp"
    copy_project(active)
    sync_project(active)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = os.environ.copy()
    env.update(
        HAMMERHEAD_CLIENT_ID="test-client",
        HAMMERHEAD_CLIENT_SECRET="test-secret",
        HAMMERHEAD_MCP_API_KEY="test-key-with-at-least-16-characters",
        HAMMERHEAD_PUBLIC_BASE_URL=f"http://127.0.0.1:{port}",
        HAMMERHEAD_HOST="127.0.0.1",
        HAMMERHEAD_PORT=str(port),
        HAMMERHEAD_DATA_DIR=str(tmp_path / "data"),
    )
    process = subprocess.Popen(
        [str(active / ".venv/bin/hammerhead-karoo-mcp")],
        cwd=active,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        for _ in range(50):
            if process.poll() is not None:
                stdout, stderr = process.communicate()
                pytest.fail(f"server exited early:\n{stdout}\n{stderr}")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as response:
                    assert response.status == 200
                    assert response.read() == b'{"status":"ok"}'
                break
            except (OSError, urllib.error.URLError):
                time.sleep(0.1)
        else:
            pytest.fail("server did not become healthy")

        request = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", data=b"{}", method="POST")
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request, timeout=2)
        assert error.value.code == 401
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def test_non_editable_package_import_does_not_need_source_tree(tmp_path: Path) -> None:
    builder = tmp_path / "build"
    copy_project(builder)
    sync_project(builder)
    environment = builder / ".venv"

    shutil.rmtree(builder / "src")

    result = subprocess.run(
        [str(environment / "bin/python"), "-c", "import hammerhead_karoo_mcp"],
        cwd=builder,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_docker_build_creates_venv_at_its_final_path() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "ENV UV_PROJECT_ENVIRONMENT=/venv" in dockerfile
    assert "COPY --from=builder /venv /venv" in dockerfile
    assert "/build/.venv" not in dockerfile


def test_native_permission_hardening_preserves_executable_scripts() -> None:
    install = (ROOT / "install/hammerhead-karoo-mcp-install.sh").read_text()
    update = (ROOT / "ct/hammerhead-karoo-mcp.sh").read_text()
    for script in (install, update):
        assert "chmod -R a=rX,u+w" in script
        assert "chmod -R a=rX " not in script
    assert 'chmod -R a=rX,u+w /opt/hammerhead-karoo-mcp "$UV_PYTHON_INSTALL_DIR"' in install
    assert 'chmod -R a=rX,u+w "$app_dir" "$UV_PYTHON_INSTALL_DIR"' in update


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker is not installed")
def test_docker_image_starts_and_serves_health() -> None:
    image = "karoo-mcp-regression:test"
    subprocess.run(["docker", "build", "-t", image, "."], cwd=ROOT, check=True)
    container = subprocess.run(
        [
            "docker", "run", "-d", "--rm",
            "-e", "HAMMERHEAD_CLIENT_ID=test-client",
            "-e", "HAMMERHEAD_CLIENT_SECRET=test-secret",
            "-e", "HAMMERHEAD_MCP_API_KEY=test-key-with-at-least-16-characters",
            "-e", "HAMMERHEAD_PUBLIC_BASE_URL=http://127.0.0.1:3001",
            image,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    try:
        for _ in range(30):
            result = subprocess.run(
                [
                    "docker", "exec", container,
                    "wget", "-qO-", "-T", "2", "http://127.0.0.1:3001/health",
                ],
                capture_output=True,
                text=True,
            )
            if result.returncode == 0:
                assert result.stdout == '{"status":"ok"}'
                break
            time.sleep(1)
        else:
            logs = subprocess.run(["docker", "logs", container], capture_output=True, text=True)
            pytest.fail(f"container did not become healthy:\n{logs.stdout}\n{logs.stderr}")
    finally:
        subprocess.run(["docker", "stop", container], capture_output=True)
