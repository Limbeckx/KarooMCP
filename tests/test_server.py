from datetime import date
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from mcp.server.fastmcp.exceptions import ToolError
from starlette.testclient import TestClient

from hammerhead_karoo_mcp import auth
from hammerhead_karoo_mcp.api import HammerheadAPIError
from hammerhead_karoo_mcp.auth import TokenStore
from hammerhead_karoo_mcp.server import Service, Settings, build_app
from hammerhead_karoo_mcp.workouts import Workout, render_fit


class FakeAPI:
    def __init__(self):
        self.creates = 0

    async def create_workout(self, content: bytes, planned_date: date):
        self.creates += 1
        return {"id": "created-1"}

    async def update_workout(self, workout_id: str, content: bytes, planned_date: date):
        return {"id": workout_id}

    async def delete_workout(self, workout_id: str):
        return {"deleted": True, "id": workout_id}


@pytest.mark.asyncio
async def test_mutations_require_confirmation_and_create_is_idempotent(tmp_path: Path):
    api = FakeAPI()
    service = Service(api=api, oauth=None, receipts_path=tmp_path / "receipts.json")
    workout = Workout.model_validate({"name": "Tempo", "steps": [{"type": "steady", "duration_seconds": 300, "power": 0.8}]})
    with pytest.raises(ValueError, match="confirm=true"):
        await service.create(workout, date(2027, 1, 2), False)
    first = await service.create(workout, date(2027, 1, 2), True)
    second = await service.create(workout, date(2027, 1, 2), True)
    assert first == {"id": "created-1"}
    assert second["idempotent_replay"] is True
    assert api.creates == 1


@pytest.mark.parametrize(
    "contents",
    [
        pytest.param(b"{", id="broken-json"),
        pytest.param(b"\xff", id="invalid-utf8"),
        pytest.param(b"[]", id="array"),
        pytest.param(b"null", id="null"),
        pytest.param(b'{"$key": null}', id="non-object-matching-receipt"),
        pytest.param(b'{"unrelated": [], "$key": {"id": "previous"}}', id="non-object-unrelated-receipt"),
        pytest.param(b'{"unrelated": 0}', id="non-object-receipt-before-new-create"),
        pytest.param(b'{"$key": {"id": "previous", "metric": NaN}}', id="non-json-number-in-receipt"),
        pytest.param(b'{"unrelated": {"id": "previous", "metric": 1e500}}', id="overflowed-number-in-receipt"),
        pytest.param(b'{"$key": {"id": "\\ud800"}}', id="unpaired-surrogate-in-receipt"),
    ],
)
async def test_corrupt_receipts_block_create_without_changing_file(tmp_path: Path, contents: bytes):
    api = FakeAPI()
    path = tmp_path / "create-receipts.json"
    service = Service(api=api, oauth=None, receipts_path=path)
    workout = Workout.model_validate({"name": "Tempo", "steps": [{"type": "steady", "duration_seconds": 60, "power": 0.8}]})
    planned_date = date(2027, 1, 2)
    key = sha256(planned_date.isoformat().encode() + b"\0" + render_fit(workout)).hexdigest()
    contents = contents.replace(b"$key", key.encode())
    path.write_bytes(contents)

    with pytest.raises(RuntimeError, match=r"repair or restore.*create-receipts\.json"):
        await service.create(workout, planned_date, True)

    assert api.creates == 0
    assert path.read_bytes() == contents
    assert set(tmp_path.iterdir()) == {path}


@pytest.mark.parametrize("payload", [
    pytest.param({"id": "invalid", "metrics": [{"value": float("inf")}]}, id="non-finite-number"),
    pytest.param({"id": "\ud800"}, id="not-utf8"),
    pytest.param([{"id": "invalid"}], id="not-an-object"),
    pytest.param({"id": "invalid", "metrics": object()}, id="not-serializable"),
])
async def test_unrecordable_create_preserves_saved_receipts(tmp_path: Path, payload: object):
    path = tmp_path / "create-receipts.json"
    first_date, bad_date, next_date = date(2027, 1, 2), date(2027, 1, 3), date(2027, 1, 4)
    calls = []

    async def create_workout(_: bytes, planned_date: date) -> object:
        calls.append(planned_date)
        return payload if planned_date == bad_date else {"id": f"created-{planned_date.day}"}

    api = SimpleNamespace(create_workout=create_workout)
    service = Service(api=api, oauth=None, receipts_path=path)
    workout = Workout.model_validate({"name": "Tempo", "steps": [{"type": "steady", "duration_seconds": 60, "power": 0.8}]})
    first = await service.create(workout, first_date, True)
    previous_receipts = path.read_bytes()

    with pytest.raises(RuntimeError, match="Hammerhead reported success.*receipt could not be recorded.*before retrying"):
        await service.create(workout, bad_date, True)
    assert calls == [first_date, bad_date]
    assert path.read_bytes() == previous_receipts
    assert set(tmp_path.iterdir()) == {path}

    assert await service.create(workout, next_date, True) == {"id": "created-4"}
    reopened = Service(api=api, oauth=None, receipts_path=path)
    assert await reopened.create(workout, first_date, True) == {**first, "idempotent_replay": True}
    assert await reopened.create(workout, next_date, True) == {"id": "created-4", "idempotent_replay": True}
    assert calls == [first_date, bad_date, next_date]


@pytest.mark.asyncio
async def test_service_rejects_unsafe_workout_id_before_calling_api(tmp_path: Path):
    api = FakeAPI()
    service = Service(api=api, oauth=None, receipts_path=tmp_path / "receipts.json")
    workout = Workout.model_validate({"name": "Tempo", "steps": [{"type": "steady", "duration_seconds": 300, "power": 0.8}]})

    with pytest.raises(HammerheadAPIError, match="Invalid workout ID"):
        await service.update("../other", workout, date(2027, 1, 2), True)
    with pytest.raises(HammerheadAPIError, match="Invalid workout ID"):
        await service.delete("../other", True)


def test_health_and_oauth_callback_reject_bad_state(tmp_path: Path):
    settings = Settings(client_id="client", client_secret="secret", mcp_api_key="a-long-random-test-key", public_base_url="http://host:3001", data_dir=tmp_path)
    app = build_app(settings, transport=httpx.MockTransport(lambda request: httpx.Response(500)))
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        response = client.get("/oauth/callback?code=x&state=bad")
        assert response.status_code == 400


def test_oauth_callback_exchanges_code_and_disables_caching(tmp_path: Path):
    def token_endpoint(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/auth/oauth/token"
        return httpx.Response(200, json={"access_token": "access", "refresh_token": "refresh", "expires_in": 3600})

    settings = Settings(client_id="client", client_secret="secret", mcp_api_key="a-long-random-test-key", public_base_url="http://host:3001", data_dir=tmp_path)
    app = build_app(settings, transport=httpx.MockTransport(token_endpoint))
    state = httpx.URL(app.state.service.authorization_url()["authorization_url"]).params["state"]
    with TestClient(app) as client:
        response = client.get(f"/oauth/callback?code=code-123&state={state}")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert (tmp_path / "tokens.json").stat().st_mode & 0o777 == 0o600


async def test_oauth_callback_can_replace_corrupt_saved_tokens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(auth, "time", SimpleNamespace(monotonic=lambda: 100.0, time=lambda: 1_800_000_000))
    path = tmp_path / "tokens.json"
    contents = b'{"access_token": ["old"]}'
    path.write_bytes(contents)
    new_token = {"access_token": "new", "refresh_token": "new-refresh", "expires_in": "3600"}

    def token_endpoint(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/auth/oauth/token"
        assert httpx.QueryParams(request.content.decode())["grant_type"] == "authorization_code"
        return httpx.Response(200, json=new_token)

    settings = Settings(client_id="client", client_secret="secret", mcp_api_key="a-long-random-test-key", data_dir=tmp_path)
    app = build_app(settings, transport=httpx.MockTransport(token_endpoint))
    transport = httpx.ASGITransport(app=app)
    async with app.state.http_client, httpx.AsyncClient(transport=transport, base_url="http://host:3001") as client:
        with pytest.raises(ToolError, match="reauthorize.*hammerhead_authorization_url"):
            await app.state.mcp.call_tool("hammerhead_auth_status", {})
        assert path.read_bytes() == contents

        state = httpx.URL(app.state.service.authorization_url()["authorization_url"]).params["state"]
        response = await client.get("/oauth/callback", params={"code": "new-code", "state": state})
        assert response.status_code == 200
        assert app.state.service.auth_status() == {"authorized": True, "expires_at": 1_800_003_600}
        assert await app.state.service.oauth.access_token() == "new"

    assert TokenStore(path).load() == {**new_token, "expires_at": 1_800_003_600}


def test_mcp_requires_bearer_auth_but_public_routes_do_not(tmp_path: Path):
    settings = Settings(
        client_id="client",
        client_secret="secret",
        mcp_api_key="a-long-random-test-key",
        public_base_url="http://host:3001",
        data_dir=tmp_path,
    )
    app = build_app(settings)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/oauth/callback").status_code == 400
        assert client.post("/mcp").status_code == 401
        authorized = client.post(
            "/mcp",
            headers={"Authorization": "Bearer a-long-random-test-key"},
        )
        assert authorized.status_code != 401


def test_mcp_exposes_expected_tools(tmp_path: Path):
    settings = Settings(client_id="client", client_secret="secret", mcp_api_key="a-long-random-test-key", public_base_url="http://host:3001", data_dir=tmp_path)
    app = build_app(settings)
    names = set(app.state.mcp._tool_manager._tools)
    assert names == {"hammerhead_auth_status", "hammerhead_authorization_url", "hammerhead_create_workout", "hammerhead_update_workout", "hammerhead_delete_workout"}


@pytest.mark.parametrize(
    ("invalid_fields", "error"),
    [
        ({"name": "Tempo\x00"}, r"XML 1\.0"),
        ({"steps": [{"type": "free_ride", "duration_seconds": "60"}]}, "valid integer"),
    ],
)
async def test_create_tool_rejects_bad_workouts_before_sending_requests(tmp_path: Path, invalid_fields: dict, error: str):
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json={"id": "created-1"})

    settings = Settings(client_id="client", client_secret="secret", mcp_api_key="a-long-random-test-key", data_dir=tmp_path)
    app = build_app(settings, transport=httpx.MockTransport(handler))
    app.state.service.oauth.token_store.save({"access_token": "token", "expires_at": 9999999999})
    try:
        with pytest.raises(ToolError, match=error):
            await app.state.mcp.call_tool("hammerhead_create_workout", {
                "workout": {"name": "Tempo", "steps": [{"type": "free_ride", "duration_seconds": 60}], **invalid_fields},
                "planned_date": "2027-01-02",
                "confirm": True,
            })
        assert requests == []
        assert not (tmp_path / "create-receipts.json").exists()
    finally:
        await app.state.http_client.aclose()
