"""Hammerhead REST client backed by a pinned OpenAPI contract."""
from __future__ import annotations

import hashlib
import re
from datetime import date
from importlib import resources
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx
import yaml

from .auth import OAuthManager

API_BASE = "https://api.hammerhead.io/v1/api"
_OPENAPI_SHA256 = "089eeaf6bbf12a37ad0a254f6d229465eb82c4e4143cb7c1d4967092f0876157"
_WORKOUT_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}")
_PERCENT_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")


class HammerheadAPIError(RuntimeError):
    pass


def _workout_path_id(workout_id: str) -> str:
    """Return an unchanged, single safe path segment or reject the ID."""
    if (
        not isinstance(workout_id, str)
        or not _WORKOUT_ID_RE.fullmatch(workout_id)
        or workout_id in {".", ".."}
        or _PERCENT_RE.search(workout_id)
    ):
        raise HammerheadAPIError("Invalid workout ID")
    try:
        decoded = unquote(workout_id, errors="strict")
    except (UnicodeDecodeError, ValueError) as exc:
        raise HammerheadAPIError("Invalid workout ID") from exc
    if decoded != workout_id or decoded in {".", ".."} or any(char in decoded for char in "/\\?#"):
        raise HammerheadAPIError("Invalid workout ID")
    return workout_id


def load_openapi() -> dict[str, Any]:
    """Load and authenticate the bundled document; never fetch it at runtime."""
    try:
        raw = resources.files(__package__).joinpath("hammerhead_openapi.yml").read_bytes()
    except (FileNotFoundError, OSError) as exc:
        raise HammerheadAPIError("Pinned Hammerhead OpenAPI document is missing") from exc
    if hashlib.sha256(raw).hexdigest() != _OPENAPI_SHA256:
        raise HammerheadAPIError("Pinned Hammerhead OpenAPI document failed its SHA-256 check")
    try:
        document = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise HammerheadAPIError("Pinned Hammerhead OpenAPI document is invalid YAML") from exc
    if not isinstance(document, dict) or not isinstance(document.get("paths"), dict):
        raise HammerheadAPIError("Pinned Hammerhead OpenAPI document has no paths")
    return document


def _operation(method: str, path: str, document: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, str]]:
    """Resolve a concrete request path to exactly one documented operation."""
    candidates = []
    for template, methods in document["paths"].items():
        if not isinstance(methods, dict) or method.lower() not in methods:
            continue
        names = re.findall(r"{([A-Za-z_][A-Za-z_0-9]*)}", template)
        parts = template.split("/")
        regex = "^"
        for index, part in enumerate(parts):
            if index:
                regex += "/"
            regex += "([^/]+)" if re.fullmatch(r"{[A-Za-z_][A-Za-z_0-9]*}", part) else re.escape(part)
        match = re.match(regex + "$", path)
        if match:
            candidates.append((template, methods[method.lower()], dict(zip(names, match.groups()))))
    if len(candidates) != 1:
        raise HammerheadAPIError(f"Hammerhead operation is not uniquely documented: {method} {path}")
    return candidates[0]


def _resolve_ref(document: dict[str, Any], reference: str) -> dict[str, Any]:
    if not reference.startswith("#/"):
        raise HammerheadAPIError("OpenAPI reference must be local")
    value: Any = document
    for part in reference[2:].split("/"):
        if not isinstance(value, dict) or part not in value:
            raise HammerheadAPIError("OpenAPI reference is missing")
        value = value[part]
    if not isinstance(value, dict):
        raise HammerheadAPIError("OpenAPI reference is not an object")
    return value


def _request_spec(
    method: str,
    path: str,
    *,
    planned_date: date | None,
    content: bytes | None,
    document: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a request solely from the pinned operation before constructing HTTP."""
    document = document if document is not None else load_openapi()
    template, operation, path_values = _operation(method, path, document)
    if operation.get("security") != [{"hammerhead_oauth": ["workout:write"]}]:
        raise HammerheadAPIError("Operation does not require the expected workout scope")

    path_template = template
    parameters = operation.get("parameters", [])
    if not isinstance(parameters, list):
        raise HammerheadAPIError("Operation parameters are invalid")
    query: dict[str, str] = {}
    for parameter in parameters:
        if not isinstance(parameter, dict):
            raise HammerheadAPIError("Operation parameter is invalid")
        name, location = parameter.get("name"), parameter.get("in")
        if location == "path":
            if name not in path_values:
                raise HammerheadAPIError("Operation path parameter is missing")
            path_template = path_template.replace("{" + name + "}", path_values[name])
        elif location == "query" and name == "plannedDate" and planned_date is not None:
            query[name] = planned_date.isoformat()
        elif location == "query" and parameter.get("required") is True:
            raise HammerheadAPIError(f"Required query parameter is unsupported: {name}")

    files: dict[str, tuple[str, bytes, str]] | None = None
    body = operation.get("requestBody")
    if content is not None:
        if not isinstance(body, dict) or not isinstance(body.get("$ref"), str):
            raise HammerheadAPIError("Operation does not document an upload body")
        request_body = _resolve_ref(document, body["$ref"])
        media = request_body.get("content", {}).get("multipart/form-data", {})
        properties = media.get("schema", {}).get("properties", {})
        file_properties = [name for name, value in properties.items() if isinstance(value, dict) and value.get("format") == "binary"]
        if len(file_properties) != 1:
            raise HammerheadAPIError("Workout upload must have exactly one binary field")
        files = {file_properties[0]: ("workout.fit", content, "application/vnd.ant.fit")}
    elif body is not None:
        raise HammerheadAPIError("Operation requires an upload body")

    return {
        "method": method.upper(),
        "path": path_template,
        "query": query,
        "files": files,
    }


class HammerheadClient:
    def __init__(self, oauth: OAuthManager, api_base: str = API_BASE):
        self.oauth = oauth
        parsed = urlsplit(api_base)
        if parsed.scheme != "https" or not parsed.hostname:
            raise HammerheadAPIError("Hammerhead API base must be an HTTPS URL")
        document = load_openapi()
        servers = document.get("servers", [])
        if not isinstance(servers, list) or len(servers) != 1 or not isinstance(servers[0], dict):
            raise HammerheadAPIError("Pinned document must have exactly one API server")
        documented_base = str(servers[0].get("url", "")).rstrip("/")
        if documented_base != api_base.rstrip("/"):
            raise HammerheadAPIError("API base does not match the pinned OpenAPI server")
        self.api_base = documented_base

    async def _request(self, method: str, path: str, *, planned_date: date | None = None, content: bytes | None = None) -> httpx.Response:
        # Validate and construct every request field before obtaining a token or sending HTTP.
        spec = _request_spec(method, path, planned_date=planned_date, content=content)
        token = await self.oauth.access_token()
        response = await self.oauth.http_client.request(
            spec["method"],
            f"{self.api_base}{spec['path']}",
            headers={"Authorization": f"Bearer {token}"},
            params=spec["query"],
            files=spec["files"],
        )
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise HammerheadAPIError(f"Hammerhead API request failed ({response.status_code})") from exc
        return response

    async def create_workout(self, content: bytes, planned_date: date) -> dict:
        response = await self._request("POST", "/workouts/file", planned_date=planned_date, content=content)
        return response.json()

    async def update_workout(self, workout_id: str, content: bytes, planned_date: date) -> dict:
        path_id = _workout_path_id(workout_id)
        response = await self._request("PUT", f"/workouts/{path_id}/file", planned_date=planned_date, content=content)
        return response.json()

    async def delete_workout(self, workout_id: str) -> dict:
        path_id = _workout_path_id(workout_id)
        await self._request("DELETE", f"/workouts/{path_id}")
        return {"deleted": True, "id": workout_id}
