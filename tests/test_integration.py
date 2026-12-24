import json
from datetime import date
from pathlib import Path

import httpx
import pytest

from hammerhead_karoo_mcp.api import HammerheadClient
from hammerhead_karoo_mcp.auth import OAuthManager, TokenStore


@pytest.mark.asyncio
async def test_mock_hammerhead_oauth_refresh_and_workout_lifecycle(tmp_path: Path):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/auth/oauth/token":
            form = dict(httpx.QueryParams(request.content.decode()))
            assert request.headers.get("authorization") is None
            assert form["client_id"] == "client"
            assert form["client_secret"] == "secret"
            if form["grant_type"] == "authorization_code":
                assert form["code"] == "code-123"
                return httpx.Response(200, json={"access_token": "expired", "refresh_token": "refresh", "expires_in": 0})
            assert form["refresh_token"] == "refresh"
            return httpx.Response(200, json={"access_token": "fresh", "refresh_token": "refresh-2", "expires_in": 3600})
        assert request.headers["authorization"] == "Bearer fresh"
        if request.method == "POST":
            assert request.url.params["plannedDate"] == "2027-01-02"
            assert b'name="file"; filename="workout.zwo"' in request.content
            return httpx.Response(201, json={"id": "w-1"})
        if request.method == "PUT":
            assert request.url.path == "/v1/api/workouts/w-1/file"
            return httpx.Response(200, json={"id": "w-1"})
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    store = TokenStore(tmp_path / "token.json")
    oauth = OAuthManager("client", "secret", "http://host:3001/oauth/callback", store, http)
    state = httpx.URL(oauth.authorization_url()).params["state"]
    await oauth.exchange_code("code-123", state)
    client = HammerheadClient(oauth, api_base="https://api.hammerhead.io/v1/api")

    created = await client.create_workout(b"<workout_file/>", date(2027, 1, 2))
    updated = await client.update_workout("w-1", b"<workout_file/>", date(2027, 1, 3))
    deleted = await client.delete_workout("w-1")

    assert created == {"id": "w-1"}
    assert updated == {"id": "w-1"}
    assert deleted == {"deleted": True, "id": "w-1"}
    assert store.load()["refresh_token"] == "refresh-2"
    await http.aclose()
