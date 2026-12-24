from datetime import date
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from hammerhead_karoo_mcp.server import Service, Settings, build_app
from hammerhead_karoo_mcp.api import HammerheadAPIError
from hammerhead_karoo_mcp.workouts import Workout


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
