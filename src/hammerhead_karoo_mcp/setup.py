"""Secure local configuration for Hammerhead Karoo MCP."""
from __future__ import annotations

import argparse
import getpass
import ipaddress
import os
import re
import secrets
import shlex
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from io import StringIO
from pathlib import Path
from urllib.parse import urlsplit


class SetupError(RuntimeError):
    """Raised when setup cannot produce a safe configuration."""


class AccountRollbackError(SetupError):
    """Raised when account state and configuration could not both be restored."""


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


_NATIVE_ENV_FILE = Path("/etc/hammerhead-karoo-mcp.env")
_ENVIRONMENT_FIELDS = frozenset({
    "HAMMERHEAD_CLIENT_ID", "HAMMERHEAD_CLIENT_SECRET", "HAMMERHEAD_MCP_API_KEY",
    "HAMMERHEAD_PUBLIC_BASE_URL", "HAMMERHEAD_PUBLIC_BASE_URL_AUTO",
    "HAMMERHEAD_HOST", "HAMMERHEAD_PORT", "HAMMERHEAD_DATA_DIR",
})
_ACCOUNT_STATE_FILES = ("tokens.json", "create-receipts.json")


def _literal_shell_value(raw_value: str) -> str:
    """Decode one static shell assignment word, without shell expansion."""
    value: list[str] = []
    quote = ""
    chars = iter(raw_value)
    for char in chars:
        if char == quote:
            quote = ""
        elif quote == "'":
            value.append(char)
        elif char == "\\":
            escaped = next(chars, None)
            if escaped is None:
                raise ValueError("unsupported line continuation")
            # Within double quotes, backslash is literal unless it escapes one of these characters.
            if quote == '"' and escaped not in '\\"$`':
                value.append(char)
            value.append(escaped)
        elif char in "$`" or (not quote and char in "~;&|<>(){}"):
            raise ValueError("unsupported shell expansion or operator")
        elif not quote and char in "'\"":
            quote = char
        elif not quote and char in " \t":
            tail = "".join(chars).lstrip(" \t")
            if tail and not tail.startswith("#"):
                raise ValueError("unexpected text after assignment")
            break
        else:
            value.append(char)
    if quote:
        raise ValueError("unclosed quote")
    return "".join(value)


def _read_shell_values(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    # Split on real shell newlines, not Unicode whitespace. Do not ignore commands in this mode.
    for number, line in enumerate(text.split("\n"), start=1):
        if "\0" in line or "\r" in line:
            raise SetupError(f"Invalid shell input in the previous environment (line {number})")
        line = line.lstrip(" \t")
        if not line or line.startswith("#"):
            continue
        match = re.match(r"(?:export[ \t]+)?([A-Za-z_][A-Za-z_0-9]*)=", line)
        if not match:
            raise SetupError(f"Expected a literal shell assignment in the previous environment (line {number})")
        name = match[1]
        try:
            value = _literal_shell_value(line[match.end():])
        except ValueError as exc:
            raise SetupError(f"Invalid {name} shell value in the previous environment (line {number}): {exc}") from exc
        if name in values:
            raise SetupError(f"Duplicate {name} in the previous environment (line {number})")
        if name in _ENVIRONMENT_FIELDS:
            values[name] = value
    return values


def _read_dotenv_values(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        line = line.lstrip()
        match = re.match(r"(?:export[ \t]+)?([A-Za-z_][A-Za-z_0-9]*)", line)
        if not match or match[1] not in _ENVIRONMENT_FIELDS:
            continue
        name = match[1]
        if name in values:
            raise SetupError(f"Duplicate {name} in the previous environment (line {number})")
        assignment = line[match.end():].lstrip()
        if not assignment.startswith("="):
            raise SetupError(f"Invalid {name} assignment in the previous environment (line {number})")
        raw_value = assignment[1:]
        trimmed_value = raw_value.lstrip()
        if not trimmed_value.startswith(("'", '"')):
            # Unquoted dotenv values are literal except for whitespace-delimited comments.
            values[name] = re.sub(r"\s+#.*", "", raw_value).strip()
            continue
        stream = StringIO(trimmed_value)
        lexer = shlex.shlex(stream, posix=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        try:
            value = lexer.get_token()
            tail = stream.read().lstrip()
            if tail and not tail.startswith("#"):
                raise ValueError("unexpected text after assignment")
            values[name] = value if value is not None else ""
        except ValueError as exc:
            raise SetupError(f"Invalid {name} value in the previous environment (line {number})") from exc
    return values


def _read_environment(path: Path, *, env_format: str | None = None) -> tuple[bytes | None, dict[str, str]]:
    """Read and validate the previous environment without evaluating the file."""
    if env_format is None:
        env_format = "shell" if path == _NATIVE_ENV_FILE else "dotenv"
    if env_format not in {"dotenv", "shell"}:
        raise SetupError("Environment format must be dotenv or shell")
    try:
        content = path.read_bytes()
    except FileNotFoundError:
        return None, {}
    except OSError as exc:
        raise SetupError(f"Could not read the previous environment file {path}") from exc
    try:
        text = content.decode("utf-8" if env_format == "shell" else "utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SetupError(f"The previous environment file {path} is not valid UTF-8") from exc

    values = _read_shell_values(text) if env_format == "shell" else _read_dotenv_values(text)
    if "HAMMERHEAD_MCP_API_KEY" in values:
        _validate_api_key(values["HAMMERHEAD_MCP_API_KEY"])
    return content, values


def _validate_api_key(value: str) -> str:
    if len(value) < 16:
        raise SetupError("HAMMERHEAD_MCP_API_KEY must contain at least 16 characters; no key was changed")
    return value


def _account_state_to_clear(previous: dict[str, str], data_dir: Path, client_id: str, client_secret: str) -> list[Path]:
    paths = []
    for name in _ACCOUNT_STATE_FILES:
        path = data_dir / name
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(mode):
            raise SetupError(f"Account state must be stored in a regular file: {name}")
        paths.append(path)
    if not paths:
        return []
    previous_id = previous.get("HAMMERHEAD_CLIENT_ID")
    previous_secret = previous.get("HAMMERHEAD_CLIENT_SECRET")
    previous_data_dir = Path(previous.get("HAMMERHEAD_DATA_DIR", ""))
    if not (
        previous_id and previous_secret and previous_data_dir.is_absolute()
        and previous_data_dir.resolve() == data_dir.resolve()
    ):
        raise SetupError(
            "Cannot establish ownership of existing account state. Restore the previous environment "
            "file with its matching absolute data directory or choose an empty --data-dir; no state was changed."
        )
    return paths if (previous_id, previous_secret) != (client_id, client_secret) else []


def _write_private_file(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", prefix=f".{path.name}.", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            os.fchmod(handle.fileno(), 0o600)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@contextmanager
def _switch_account(env_file: Path, previous_environment: bytes | None, state_files: list[Path], stdout: object) -> Iterator[None]:
    if not state_files:
        yield
        return
    if previous_environment is None:
        raise SetupError("The previous environment is required before replacing account state")
    backup = Path(tempfile.mkdtemp(prefix=".account-backup-", dir=state_files[0].parent))
    environment_backup = backup / "previous.env"
    moved: list[Path] = []
    try:
        _write_private_file(environment_backup, previous_environment)
        for path in state_files:
            os.replace(path, backup / path.name)
            moved.append(path)
        yield
    except (Exception, KeyboardInterrupt):
        try:
            try:
                current_environment = env_file.read_bytes()
            except FileNotFoundError:
                current_environment = None
            if current_environment != previous_environment:
                _write_private_file(env_file, previous_environment)
            # Reverse the token-first moves so tokens stay inactive if restoring receipts fails.
            for path in reversed(moved):
                os.replace(backup / path.name, path)
        except OSError as exc:
            raise AccountRollbackError(
                f"Could not roll back account reconfiguration; preserve the private backup at {backup}"
            ) from exc
        try:
            environment_backup.unlink(missing_ok=True)
            backup.rmdir()
        except OSError:
            print(
                f"Configuration restored; remove the private backup at {backup} after verifying recovery.",
                file=stdout,
            )
        raise
    else:
        try:
            for path in moved:
                (backup / path.name).unlink()
            environment_backup.unlink()
            backup.rmdir()
        except OSError:
            print(f"Configuration saved; remove the private backup at {backup} after verifying the new configuration.", file=stdout)


def write_environment(
    path: Path,
    *,
    client_id: str,
    client_secret: str,
    public_base_url: str,
    host: str,
    port: int,
    data_dir: Path,
    auto_public_base_url: bool = False,
    env_format: str | None = None,
    key_factory: Callable[[], str] = lambda: secrets.token_hex(32),
) -> str:
    """Atomically write a private, shell-sourceable service environment."""
    path = Path(path)
    _, previous = _read_environment(path, env_format=env_format)
    api_key = previous.get("HAMMERHEAD_MCP_API_KEY")
    if api_key is None:
        api_key = _validate_api_key(key_factory())
    values = {
        "HAMMERHEAD_CLIENT_ID": client_id,
        "HAMMERHEAD_CLIENT_SECRET": client_secret,
        "HAMMERHEAD_MCP_API_KEY": api_key,
        "HAMMERHEAD_PUBLIC_BASE_URL": public_base_url,
        "HAMMERHEAD_PUBLIC_BASE_URL_AUTO": "1" if auto_public_base_url else "0",
        "HAMMERHEAD_HOST": host,
        "HAMMERHEAD_PORT": str(port),
        "HAMMERHEAD_DATA_DIR": str(data_dir),
    }
    if not client_id or not client_secret:
        raise SetupError("Hammerhead client ID and client secret must not be empty")
    content = "".join(f"export {name}={_shell_quote(value)}\n" for name, value in values.items())
    _write_private_file(path, content.encode("utf-8"))
    return api_key


def _ipv4(value: str) -> str:
    try:
        address = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError as exc:
        raise argparse.ArgumentTypeError("must be a valid IPv4 address") from exc
    if address.is_loopback or address.is_unspecified:
        raise argparse.ArgumentTypeError("must be a non-loopback IPv4 address")
    return str(address)


def _parser(environ: dict[str, str], *, fixed_env_format: str | None = None) -> argparse.ArgumentParser:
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
        default=Path(environ.get("HAMMERHEAD_SETUP_ENV_FILE", _NATIVE_ENV_FILE)),
    )
    parser.add_argument(
        "--env-format",
        choices=(fixed_env_format,) if fixed_env_format is not None else ("dotenv", "shell"),
        default=fixed_env_format,
        help="syntax of the previous environment (default: shell for /etc/hammerhead-karoo-mcp.env, dotenv otherwise)",
    )
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    url_mode = parser.add_mutually_exclusive_group()
    url_mode.add_argument("--public-base-url", help="fixed public HTTP(S) base URL, e.g. behind a reverse proxy")
    url_mode.add_argument("--auto-public-base-url", action="store_true", help="derive the public URL from the local IPv4 address")
    parser.add_argument("--non-interactive", action="store_true")
    return parser


def _legacy_auto_url(url: str, port: str) -> bool:
    match = re.fullmatch(r"http://([0-9.]+):([0-9]+)", url)
    if not match or match[2] != port:
        return False
    try:
        _ipv4(match[1])
    except argparse.ArgumentTypeError:
        return False
    return True


def _public_url(args: argparse.Namespace, environment: dict[str, str], previous: dict[str, str]) -> str | None:
    """Return the configured fixed URL, or None for automatic detection."""
    url_key = "HAMMERHEAD_PUBLIC_BASE_URL"
    auto_key = "HAMMERHEAD_PUBLIC_BASE_URL_AUTO"
    if args.public_base_url is not None:
        return args.public_base_url
    if args.auto_public_base_url or args.ip:
        return None
    if url_key in environment or auto_key in environment:
        if environment.get(auto_key) == "1":
            return None
        if url_key in environment:
            return environment[url_key]
    url = previous.get(url_key)
    mode = previous.get(auto_key)
    if mode == "1" or (mode is None and url is not None and _legacy_auto_url(url, previous.get("HAMMERHEAD_PORT", "3001"))):
        return None
    return url


def _validate_public_url(url: str) -> str:
    error = "Public base URL must be an absolute HTTP(S) URL without credentials, query or fragment"
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 or char in "\\?#" for char in url):
        raise SetupError(error)
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise SetupError(error) from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or port == 0:
        raise SetupError(error)
    return url.rstrip("/")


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
    previous_environment, previous = _read_environment(args.env_file, env_format=args.env_format)

    defaults = previous | environment
    try:
        port = args.port if args.port is not None else int(defaults.get("HAMMERHEAD_PORT", "3001"))
    except ValueError as exc:
        raise SetupError("Port must be an integer between 1 and 65535") from exc
    if not 1 <= port <= 65535:
        raise SetupError("Port must be between 1 and 65535")
    host = args.host if args.host is not None else defaults.get("HAMMERHEAD_HOST", "0.0.0.0")
    data_dir = args.data_dir or Path(defaults.get("HAMMERHEAD_DATA_DIR", "/var/lib/hammerhead-karoo-mcp"))
    configured_url = _public_url(args, environment, previous)
    if configured_url is None:
        ip = args.ip or detector()
        print(f"Detected local IPv4 address: {ip}", file=stdout)
        base_url = f"http://{ip}:{port}"
    else:
        base_url = _validate_public_url(configured_url)
    client_id = args.client_id
    client_secret = args.client_secret
    if args.non_interactive and (not client_id or not client_secret):
        raise SetupError("Client ID and secret are required in non-interactive mode")
    if not client_id:
        client_id = input_func("Hammerhead client ID: ")
    if not client_secret:
        client_secret = getpass_func("Hammerhead client secret: ")

    state_to_clear = _account_state_to_clear(previous, data_dir, client_id, client_secret)
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(data_dir, 0o700)
    with _switch_account(args.env_file, previous_environment, state_to_clear, stdout):
        write_environment(
            args.env_file,
            client_id=client_id,
            client_secret=client_secret,
            public_base_url=base_url,
            auto_public_base_url=configured_url is None,
            host=host,
            port=port,
            data_dir=data_dir,
            env_format=args.env_format,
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
    if state_to_clear:
        print("Hammerhead credentials changed; previous OAuth tokens and create receipts are no longer active.", file=stdout)
    return 0


def main() -> None:
    try:
        raise SystemExit(run_setup())
    except SetupError as exc:
        print(f"Setup failed: {exc}", file=sys.stderr)
        raise SystemExit(3 if isinstance(exc, AccountRollbackError) else 2) from exc
