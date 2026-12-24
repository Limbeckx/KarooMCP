import asyncio
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from hammerhead_karoo_mcp.auth import OAuthManager, TokenStore


@pytest.mark.asyncio
async def test_authorization_url_contains_exact_redirect_scope_and_one_time_state(tmp_path: Path):
    manager = OAuthManager(
        client_id="test-client",
        client_secret="test-secret",
        redirect_uri="http://192.0.2.10:3001/oauth/callback",
        token_store=TokenStore(tmp_path / "tokens.json"),
        http_client=httpx.AsyncClient(),
    )
    try:
        url = manager.authorization_url()
        query = parse_qs(urlparse(url).query)
        assert urlparse(url).path == "/v1/auth/oauth/authorize"
        assert query["client_id"] == ["test-client"]
        assert query["redirect_uri"] == ["http://192.0.2.10:3001/oauth/callback"]
        assert query["scope"] == ["workout:write"]
        assert query["response_type"] == ["code"]
        assert len(query["state"][0]) >= 32
        assert manager.consume_state(query["state"][0]) is True
        assert manager.consume_state(query["state"][0]) is False
    finally:
        await manager.http_client.aclose()


def test_token_store_writes_private_file(tmp_path: Path):
    path = tmp_path / "tokens.json"
    store = TokenStore(path)
    store.save({"access_token": "a", "refresh_token": "r", "expires_in": 3600})
    assert path.stat().st_mode & 0o777 == 0o600
    assert store.load()["refresh_token"] == "r"


def test_readers_see_previous_tokens_until_replacement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "tokens.json"
    store = TokenStore(path)
    old = {"access_token": "previous", "refresh_token": "previous-refresh"}
    new = {"access_token": "current", "refresh_token": "current-refresh"}
    store.save(old)
    previous = path.read_bytes()
    snapshots: list[bytes] = []
    original_dump = json.dump

    def inspect_incomplete_write(payload, handle):
        handle.write("{")
        handle.flush()
        snapshots.append(path.read_bytes())
        handle.seek(0)
        original_dump(payload, handle)

    monkeypatch.setattr(json, "dump", inspect_incomplete_write)
    store.save(new)

    assert snapshots == [previous]
    assert store.load() == new
    assert path.stat().st_mode & 0o777 == 0o600


def test_failed_token_save_preserves_previous_file(tmp_path: Path):
    path = tmp_path / "tokens.json"
    store = TokenStore(path)
    store.save({"access_token": "previous"})
    previous = path.read_bytes()

    with pytest.raises(TypeError, match="not JSON serializable"):
        store.save({"access_token": "new", "unexpected": object()})

    assert path.read_bytes() == previous
    assert set(tmp_path.iterdir()) == {path}


async def test_concurrent_access_token_calls_share_one_refresh(tmp_path: Path):
    store = TokenStore(tmp_path / "tokens.json")
    store.save({"access_token": "expired", "refresh_token": "original", "expires_in": -60})
    first_refresh = asyncio.Event()
    second_access = asyncio.Event()
    release_refresh = asyncio.Event()
    refreshes: list[str] = []

    async def token_endpoint(request: httpx.Request) -> httpx.Response:
        form = httpx.QueryParams(request.content.decode())
        assert form["grant_type"] == "refresh_token"
        refreshes.append(form["refresh_token"])
        number = len(refreshes)
        if number == 1:
            first_refresh.set()
            await release_refresh.wait()
        return httpx.Response(200, json={"access_token": f"fresh-{number}", "refresh_token": f"rotated-{number}", "expires_in": 3600})

    async with httpx.AsyncClient(transport=httpx.MockTransport(token_endpoint)) as http:
        manager = OAuthManager("client", "secret", "http://host:3001/oauth/callback", store, http)

        async def access_second() -> str:
            second_access.set()
            return await manager.access_token()

        async with asyncio.timeout(5), asyncio.TaskGroup() as group:
            first = group.create_task(manager.access_token())
            await first_refresh.wait()
            second = group.create_task(access_second())
            await second_access.wait()
            release_refresh.set()

    assert refreshes == ["original"]
    assert first.result() == second.result() == "fresh-1"
    assert store.load()["refresh_token"] == "rotated-1"


async def test_in_flight_refresh_cannot_overwrite_reauthorization(tmp_path: Path):
    store = TokenStore(tmp_path / "tokens.json")
    store.save({"access_token": "expired", "refresh_token": "original", "expires_in": -60})
    refresh_started = asyncio.Event()
    reauthorization_started = asyncio.Event()
    release_refresh = asyncio.Event()

    async def token_endpoint(request: httpx.Request) -> httpx.Response:
        form = httpx.QueryParams(request.content.decode())
        if form["grant_type"] == "refresh_token":
            refresh_started.set()
            await release_refresh.wait()
            return httpx.Response(200, json={"access_token": "refreshed", "refresh_token": "rotated", "expires_in": 3600})
        assert form["grant_type"] == "authorization_code"
        assert form["code"] == "new-code"
        return httpx.Response(200, json={"access_token": "reauthorized", "refresh_token": "new-refresh", "expires_in": 3600})

    async with httpx.AsyncClient(transport=httpx.MockTransport(token_endpoint)) as http:
        manager = OAuthManager("client", "secret", "http://host:3001/oauth/callback", store, http)
        state = httpx.URL(manager.authorization_url()).params["state"]

        async def reauthorize() -> dict:
            reauthorization_started.set()
            return await manager.exchange_code("new-code", state)

        async with asyncio.timeout(5), asyncio.TaskGroup() as group:
            group.create_task(manager.access_token())
            await refresh_started.wait()
            reauthorization = group.create_task(reauthorize())
            await reauthorization_started.wait()
            release_refresh.set()

        assert reauthorization.result()["access_token"] == "reauthorized"
        assert await manager.access_token() == "reauthorized"
        assert store.load()["refresh_token"] == "new-refresh"
