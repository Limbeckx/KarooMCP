"""Hammerhead workout upload API client."""
from __future__ import annotations

from datetime import date
import re
from urllib.parse import unquote

import httpx

from .auth import OAuthManager

API_BASE = "https://api.hammerhead.io/v1/api"
_WORKOUT_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}")
_PERCENT_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")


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


class HammerheadAPIError(RuntimeError):
    pass


class HammerheadClient:
    def __init__(self, oauth: OAuthManager, api_base: str = API_BASE):
        self.oauth = oauth
        self.api_base = api_base.rstrip("/")

    async def _request(self, method: str, path: str, *, planned_date: date | None = None, content: bytes | None = None) -> httpx.Response:
        token = await self.oauth.access_token()
        params = {"plannedDate": planned_date.isoformat()} if planned_date else None
        files = {"file": ("workout.zwo", content, "application/xml")} if content is not None else None
        response = await self.oauth.http_client.request(method, f"{self.api_base}{path}", headers={"Authorization": f"Bearer {token}"}, params=params, files=files)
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
