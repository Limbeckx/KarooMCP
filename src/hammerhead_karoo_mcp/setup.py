"""Secure local configuration for Hammerhead Karoo MCP."""
from __future__ import annotations

import argparse
import getpass
import ipaddress
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path


class SetupError(RuntimeError):
    """Raised when setup cannot produce a safe configuration."""


def detect_primary_ipv4(
    *,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str:
    """Return the primary non-loopback IPv4 selected by the route table."""
    try:
        result = run(
            ["ip", "-4", "route", "get", "1.1.1.1"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise SetupError(f"Could not detect a primary non-loopback IPv4 address: {exc}") from exc
    if result.returncode == 0:
        match = re.search(r"(?:^|\s)src\s+(\S+)", result.stdout)
        if match:
            try:
                address = ipaddress.IPv4Address(match.group(1))
            except ipaddress.AddressValueError:
                pass
            else:
                if not address.is_loopback and not address.is_unspecified:
                    return str(address)
    detail = result.stderr.strip() or "no usable route source was returned"
    try:
        fallback = run(
            ["ip", "-4", "-o", "addr", "show", "scope", "global"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise SetupError(f"Could not detect a primary non-loopback IPv4 address: {exc}") from exc
    if fallback.returncode == 0:
        for candidate in re.findall(r"\binet\s+(\d+(?:\.\d+){3})/\d+", fallback.stdout):
            try:
                address = ipaddress.IPv4Address(candidate)
            except ipaddress.AddressValueError:
                continue
            if not address.is_loopback and not address.is_unspecified:
                return str(address)
    fallback_detail = fallback.stderr.strip()
    if fallback_detail:
        detail = f"{detail}; {fallback_detail}"
    raise SetupError(f"Could not detect a primary non-loopback IPv4 address ({detail})")


def _shell_quote(value: str) -> str:
    if "\n" in value or "\r" in value or "\0" in value:
        raise SetupError("Configuration values must be a single line and contain no NUL bytes")
    return "'" + value.replace("'", "'\"'\"'") + "'"


def _read_shell_value(path: Path, name: str) -> str | None:
    if not path.exists():
        return None
    for line in path.read_text().splitlines():
        match = re.fullmatch(rf"(?:export\s+)?{re.escape(name)}=(.+)", line)
        if not match:
            continue
        try:
            values = shlex.split(match.group(1), comments=False, posix=True)
        except ValueError as exc:
            raise SetupError(f"Existing {name} in {path} is not valid shell syntax") from exc
        if len(values) != 1:
            raise SetupError(f"Existing {name} in {path} is invalid")
        return values[0]
    return None


def _existing_api_key(path: Path) -> str | None:
    if not path.exists():
        return None
    for line in path.read_text().splitlines():
        match = re.fullmatch(r"export\s+HAMMERHEAD_MCP_API_KEY=(.+)", line)
        if not match:
            continue
        try:
            values = shlex.split(match.group(1), comments=False, posix=True)
        except ValueError as exc:
            raise SetupError(f"Existing MCP API key in {path} is not valid shell syntax") from exc
        if len(values) != 1 or not values[0]:
            raise SetupError(f"Existing MCP API key in {path} is invalid")
        return values[0]
    return None


def _account_credentials_changed(path: Path, client_id: str, client_secret: str) -> bool:
    if not path.exists():
        return False
    previous_id = _read_shell_value(path, "HAMMERHEAD_CLIENT_ID")
    previous_secret = _read_shell_value(path, "HAMMERHEAD_CLIENT_SECRET")
    return previous_id != client_id or previous_secret != client_secret


def write_environment(
    path: Path,
    *,
    client_id: str,
    client_secret: str,
    public_base_url: str,
    host: str,
    port: int,
    data_dir: Path,
    key_factory: Callable[[], str] = lambda: secrets.token_hex(32),
) -> str:
    """Atomically write a private, shell-sourceable service environment."""
    path = Path(path)
    api_key = _existing_api_key(path) or key_factory()
    values = {
        "HAMMERHEAD_CLIENT_ID": client_id,
        "HAMMERHEAD_CLIENT_SECRET": client_secret,
        "HAMMERHEAD_MCP_API_KEY": api_key,
        "HAMMERHEAD_PUBLIC_BASE_URL": public_base_url,
        "HAMMERHEAD_HOST": host,
        "HAMMERHEAD_PORT": str(port),
        "HAMMERHEAD_DATA_DIR": str(data_dir),
    }
    if not client_id or not client_secret:
        raise SetupError("Hammerhead client ID and client secret must not be empty")
    content = "".join(f"export {name}={_shell_quote(value)}\n" for name, value in values.items())
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_name: str | None = None
    try:
        fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
        temporary_name = None
        os.chmod(path, 0o600)
    finally:
        if temporary_name is not None:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass
    return api_key


def _ipv4(value: str) -> str:
    try:
        address = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError as exc:
        raise argparse.ArgumentTypeError("must be a valid IPv4 address") from exc
    if address.is_loopback or address.is_unspecified:
        raise argparse.ArgumentTypeError("must be a non-loopback IPv4 address")
    return str(address)


def _parser(environ: dict[str, str]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Configure Hammerhead Karoo MCP securely")
    parser.add_argument("--client-id", default=environ.get("HAMMERHEAD_CLIENT_ID") or environ.get("var_client_id"))
    parser.add_argument(
        "--client-secret",
        default=environ.get("HAMMERHEAD_CLIENT_SECRET") or environ.get("var_client_secret"),
        help="prefer HAMMERHEAD_CLIENT_SECRET to avoid exposing the secret in process arguments",
    )
    parser.add_argument("--ip", type=_ipv4, help="override automatic primary IPv4 detection")
    parser.add_argument(
        "--env-file",
        type=Path,
        default=Path(environ.get("HAMMERHEAD_SETUP_ENV_FILE", "/etc/hammerhead-karoo-mcp.env")),
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(environ.get("HAMMERHEAD_DATA_DIR", "/var/lib/hammerhead-karoo-mcp")),
    )
    parser.add_argument("--host", default=environ.get("HAMMERHEAD_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(environ.get("HAMMERHEAD_PORT", "3001")))
    parser.add_argument("--non-interactive", action="store_true")
    return parser


def run_setup(
    argv: list[str] | None = None,
    *,
    environ: dict[str, str] | None = None,
    detector: Callable[[], str] = detect_primary_ipv4,
    input_func: Callable[[str], str] = input,
    getpass_func: Callable[[str], str] = getpass.getpass,
    stdout: object = sys.stdout,
) -> int:
    """Configure the local server; dependencies are injectable for safe tests."""
    environment = dict(os.environ if environ is None else environ)
    args = _parser(environment).parse_args(argv)
    if not 1 <= args.port <= 65535:
        raise SetupError("Port must be between 1 and 65535")

    ip = args.ip or detector()
    print(f"Detected local IPv4 address: {ip}", file=stdout)
    client_id = args.client_id
    client_secret = args.client_secret
    if args.non_interactive and (not client_id or not client_secret):
        raise SetupError("Client ID and secret are required in non-interactive mode")
    if not client_id:
        client_id = input_func("Hammerhead client ID: ")
    if not client_secret:
        client_secret = getpass_func("Hammerhead client secret: ")

    base_url = f"http://{ip}:{args.port}"
    args.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(args.data_dir, 0o700)
    account_changed = _account_credentials_changed(args.env_file, client_id, client_secret)
    previous_environment = args.env_file.read_bytes() if args.env_file.exists() else None
    previous_state: dict[str, bytes] = {}
    if account_changed:
        try:
            for name in ("tokens.json", "create-receipts.json"):
                state_path = args.data_dir / name
                try:
                    previous_state[name] = state_path.read_bytes()
                except FileNotFoundError:
                    pass
                state_path.unlink(missing_ok=True)
            write_environment(
                args.env_file,
                client_id=client_id,
                client_secret=client_secret,
                public_base_url=base_url,
                host=args.host,
                port=args.port,
                data_dir=args.data_dir,
            )
        except Exception:
            if previous_environment is not None:
                temporary = args.env_file.with_name(f".{args.env_file.name}.rollback")
                temporary.write_bytes(previous_environment)
                os.chmod(temporary, 0o600)
                os.replace(temporary, args.env_file)
            for name, content in previous_state.items():
                state_path = args.data_dir / name
                temporary = state_path.with_name(f".{name}.rollback")
                temporary.write_bytes(content)
                os.chmod(temporary, 0o600)
                os.replace(temporary, state_path)
            raise
    else:
        write_environment(
            args.env_file,
            client_id=client_id,
            client_secret=client_secret,
            public_base_url=base_url,
            host=args.host,
            port=args.port,
            data_dir=args.data_dir,
        )
    print(f"Hammerhead callback: {base_url}/oauth/callback", file=stdout)
    print(f"MCP endpoint: {base_url}/mcp", file=stdout)
    print(f"Health endpoint: {base_url}/health", file=stdout)
    print(
        "WARNING: You must register the exact callback URL above in Hammerhead's developer dashboard; "
        "the API cannot update dashboard redirect URLs automatically.",
        file=stdout,
    )
    print(f"Configuration written privately to {args.env_file}; the MCP API key was not displayed.", file=stdout)
    if account_changed:
        print("Hammerhead credentials changed; previous OAuth tokens and create receipts were cleared.", file=stdout)
    return 0


def main() -> None:
    try:
        raise SystemExit(run_setup())
    except SetupError as exc:
        print(f"Setup failed: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
