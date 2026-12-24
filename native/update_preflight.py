#!/usr/bin/env python3
"""Validate native update settings without importing the installed application."""
from __future__ import annotations

import ipaddress
import re
import sys
from pathlib import Path

_FIELDS = frozenset({
    "HAMMERHEAD_CLIENT_ID", "HAMMERHEAD_CLIENT_SECRET", "HAMMERHEAD_MCP_API_KEY",
    "HAMMERHEAD_PUBLIC_BASE_URL", "HAMMERHEAD_PUBLIC_BASE_URL_AUTO",
    "HAMMERHEAD_HOST", "HAMMERHEAD_PORT", "HAMMERHEAD_DATA_DIR",
})


class PreflightError(RuntimeError):
    pass


def literal_shell_value(raw: str) -> str:
    value: list[str] = []
    quote = ""
    chars = iter(raw)
    for char in chars:
        if char == quote:
            quote = ""
        elif quote == "'":
            value.append(char)
        elif char == "\\":
            escaped = next(chars, None)
            if escaped is None:
                raise ValueError("unsupported line continuation")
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


def read_shell_values(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for number, line in enumerate(text.split("\n"), 1):
        if "\0" in line or "\r" in line:
            raise PreflightError(f"Invalid shell input in the previous environment (line {number})")
        line = line.lstrip(" \t")
        if not line or line.startswith("#"):
            continue
        match = re.match(r"(?:export[ \t]+)?([A-Za-z_][A-Za-z_0-9]*)=", line)
        if not match:
            raise PreflightError(f"Expected a literal shell assignment (line {number})")
        name = match[1]
        try:
            value = literal_shell_value(line[match.end():])
        except ValueError as exc:
            raise PreflightError(f"Invalid {name} shell value (line {number}): {exc}") from exc
        if name in values:
            raise PreflightError(f"Duplicate {name} (line {number})")
        if name in _FIELDS:
            values[name] = value
    return values


def read_environment(path: Path) -> dict[str, str]:
    try:
        text = path.read_bytes().decode("utf-8")
        values = read_shell_values(text)
        key = values.get("HAMMERHEAD_MCP_API_KEY")
        if key is not None and len(key) < 16:
            raise PreflightError("HAMMERHEAD_MCP_API_KEY must contain at least 16 characters")
        return values
    except (OSError, UnicodeError) as exc:
        raise PreflightError(f"Could not read the previous environment file {path}") from exc


def health_url(config: Path, app: Path, staging: Path, previous: Path, python: Path, lock: Path) -> str:
    values = read_environment(config)
    if (app / ".env").exists() and not {"HAMMERHEAD_HOST", "HAMMERHEAD_PORT"} <= values.keys():
        raise PreflightError("Set HAMMERHEAD_HOST and HAMMERHEAD_PORT in the native environment file before updating")
    port = values.get("HAMMERHEAD_PORT", "3001")
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise PreflightError("HAMMERHEAD_PORT must be a decimal port between 1 and 65535")
    host = values.get("HAMMERHEAD_HOST", "0.0.0.0")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        label = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
        if len(host) > 253 or not re.fullmatch(rf"{label}(?:\.{label})*\.?", host) or re.fullmatch(r"[0-9.]+", host):
            raise PreflightError("HAMMERHEAD_HOST must be an IPv4 address, IPv6 address, or hostname")
    else:
        if ip.version == 6:
            if ip.scope_id and not re.fullmatch(r"[A-Za-z0-9_.-]+", ip.scope_id):
                raise PreflightError("HAMMERHEAD_HOST has an invalid IPv6 scope")
            host = "[::1]" if ip.is_unspecified else f"[{str(ip).replace('%', '%25')}]"
        else:
            host = "127.0.0.1" if ip.is_unspecified else str(ip)
    try:
        data_dir = Path(values.get("HAMMERHEAD_DATA_DIR", ""))
        if not data_dir.is_absolute() or data_dir != data_dir.resolve():
            raise PreflightError("HAMMERHEAD_DATA_DIR must be an absolute path without symlinks or '..'")
        for path in (app, staging, previous, python, lock):
            if path.is_symlink():
                raise PreflightError("Native runtime directories must not be symlinks")
            runtime = path.resolve()
            if data_dir.is_relative_to(runtime) or runtime.is_relative_to(data_dir):
                raise PreflightError("HAMMERHEAD_DATA_DIR must not overlap a native runtime or update lock")
    except (OSError, ValueError) as exc:
        raise PreflightError(f"Invalid native data path: {exc}") from exc
    return f"http://{host}:{int(port)}/health"


def main() -> int:
    if len(sys.argv) != 7:
        print("usage: update_preflight.py ENV APP STAGING PREVIOUS PYTHON LOCK", file=sys.stderr)
        return 2
    try:
        print(health_url(Path(sys.argv[1]), *map(Path, sys.argv[2:])))
        return 0
    except PreflightError as exc:
        print(f"Invalid native environment: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
