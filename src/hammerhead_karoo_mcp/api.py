"""Hammerhead workout upload API client."""
from __future__ import annotations

from datetime import date

import httpx

from .auth import OAuthManager

API_BASE = "https://api.hammerhead.io/v1/api"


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
        response = await self._request("PUT", f"/workouts/{workout_id}/file", planned_date=planned_date, content=content)
        return response.json()

    async def delete_workout(self, workout_id: str) -> dict:
        await self._request("DELETE", f"/workouts/{workout_id}")
        return {"deleted": True, "id": workout_id}
