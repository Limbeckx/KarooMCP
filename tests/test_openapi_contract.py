"""Pinned Hammerhead OpenAPI contract tests."""
from __future__ import annotations

import hashlib
from datetime import date
from pathlib import Path

import httpx
import pytest

from hammerhead_karoo_mcp.api import HammerheadAPIError, HammerheadClient
from hammerhead_karoo_mcp.auth import OAuthManager, TokenStore

EXPECTED_SHA256 = "089eeaf6bbf12a37ad0a254f6d229465eb82c4e4143cb7c1d4967092f0876157"


def client_for(tmp_path: Path, requests: list[httpx.Request]):
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/v1/auth/oauth/token":
            return httpx.Response(200, json={"access_token": "token", "expires_in": 3600})
        if request.method == "POST":
            return httpx.Response(201, json={"id": "workout-1"})
        if request.method == "PUT":
            return httpx.Response(200, json={"id": "workout-1"})
        return httpx.Response(204)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    store = TokenStore(tmp_path / "tokens.json")
    store.save({"access_token": "token", "expires_at": 9_999_999_999})
    oauth = OAuthManager("client", "secret", "http://host:3001/oauth/callback", store, http)
    return HammerheadClient(oauth), http


@pytest.mark.asyncio
async def test_create_uses_documented_operation_and_query_name(tmp_path: Path):
    requests: list[httpx.Request] = []
    client, http = client_for(tmp_path, requests)
    try:
        await client.create_workout(b"<workout_file/>", date(2027, 1, 2))
        assert len(requests) == 1
        request = requests[0]
        assert request.method == "POST"
        assert request.url.path == "/v1/api/workouts/file"
        assert request.url.params["plannedDate"] == "2027-01-02"
        assert "planned_date" not in request.url.params
        assert b'name="file"' in request.content
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_invalid_operation_is_rejected_before_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from hammerhead_karoo_mcp import api

    requests: list[httpx.Request] = []
    client, http = client_for(tmp_path, requests)
    monkeypatch.setattr(api, "_operation", lambda method, path, document: (_ for _ in ()).throw(HammerheadAPIError("not documented")))
    try:
        with pytest.raises(HammerheadAPIError, match="not documented"):
            await client.create_workout(b"<workout_file/>", date(2027, 1, 2))
        assert requests == []
    finally:
        await http.aclose()


def test_request_spec_uses_documented_path_query_and_binary_field():
    from hammerhead_karoo_mcp import api

    document = api.load_openapi()
    created = api._request_spec("POST", "/workouts/file", planned_date=date(2027, 1, 2), content=b"workout", document=document)
    assert created == {
        "method": "POST",
        "path": "/workouts/file",
        "query": {"plannedDate": "2027-01-02"},
        "files": {"file": ("workout.zwo", b"workout", "application/xml")},
    }
    updated = api._request_spec("PUT", "/workouts/w-1/file", planned_date=date(2027, 1, 3), content=b"workout", document=document)
    assert updated["path"] == "/workouts/w-1/file"
    assert updated["query"] == {"plannedDate": "2027-01-03"}
    deleted = api._request_spec("DELETE", "/workouts/w-1", planned_date=None, content=None, document=document)
    assert deleted == {"method": "DELETE", "path": "/workouts/w-1", "query": {}, "files": None}


def test_undocumented_operation_is_rejected_before_http():
    from hammerhead_karoo_mcp import api

    with pytest.raises(HammerheadAPIError, match="not uniquely documented"):
        api._request_spec("GET", "/workouts", planned_date=None, content=None)


def test_pinned_document_hash_and_operations():
    document = Path(__file__).parents[1] / "src/hammerhead_karoo_mcp/hammerhead_openapi.yml"
    assert hashlib.sha256(document.read_bytes()).hexdigest() == EXPECTED_SHA256
    from hammerhead_karoo_mcp import api

    schema = api.load_openapi()
    for method, path in [
        ("POST", "/workouts/file"),
        ("PUT", "/workouts/{workoutId}/file"),
        ("DELETE", "/workouts/{workoutId}"),
    ]:
        operation = schema["paths"][path][method.lower()]
        assert operation["security"] == [{"hammerhead_oauth": ["workout:write"]}]
    for path in ["/workouts/file", "/workouts/{workoutId}/file"]:
        operation = schema["paths"][path]["post" if path == "/workouts/file" else "put"]
        assert operation["requestBody"]["$ref"] == "#/components/requestBodies/WorkoutUpload"
        assert any(p["name"] == "plannedDate" and p["in"] == "query" for p in operation["parameters"])
