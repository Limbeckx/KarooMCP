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
