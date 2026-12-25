"""Streamable HTTP MCP server and web routes."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import time
from datetime import date
from pathlib import Path
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP
from pydantic import Field, HttpUrl
from pydantic_settings import BaseSettings, SettingsConfigDict
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.middleware.base import BaseHTTPMiddleware

from .api import HammerheadClient, _workout_path_id
from .auth import OAuthError, OAuthManager, TokenStore
from .workouts import Intervals, Workout, render_fit, render_zwo


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="HAMMERHEAD_", env_file=".env", extra="ignore")
    client_id: str
    client_secret: str
    mcp_api_key: str = Field(min_length=16)
    public_base_url: str = "http://localhost:3001"
    host: str = "0.0.0.0"
    port: int = Field(default=3001, ge=1, le=65535)
    data_dir: Path = Path("./data")

    @property
    def redirect_uri(self) -> str:
        return f"{self.public_base_url.rstrip('/')}/oauth/callback"


def _encode_receipts(receipts: object) -> bytes:
    if not isinstance(receipts, dict) or any(not isinstance(receipt, dict) for receipt in receipts.values()):
        raise ValueError("Receipts must be a JSON object of receipt objects")
    return json.dumps(receipts, ensure_ascii=False, allow_nan=False).encode("utf-8")


class Service:
    def __init__(self, api: Any, oauth: OAuthManager | None, receipts_path: Path):
        self.api = api
        self.oauth = oauth
        self.receipts_path = receipts_path
        self._create_lock = asyncio.Lock()

    def auth_status(self) -> dict:
        token = self.oauth.token_store.load() if self.oauth else None
        return {"authorized": bool(token), "expires_at": token.get("expires_at") if token else None}

    def authorization_url(self) -> dict:
        if not self.oauth:
            raise OAuthError("OAuth is not configured")
        return {"authorization_url": self.oauth.authorization_url(), "redirect_uri": self.oauth.redirect_uri}

    def _receipts(self) -> dict:
        recovery = (
            "Saved workout receipts are corrupt or unreadable; "
            f"repair or restore {self.receipts_path.name} before retrying"
        )
        try:
            receipts = json.loads(self.receipts_path.read_text(encoding="utf-8"))
            _encode_receipts(receipts)
        except FileNotFoundError:
            return {}
        except (OSError, TypeError, ValueError, RecursionError) as exc:
            raise RuntimeError(recovery) from exc
        return receipts

    def _save_receipts(self, receipts: dict) -> None:
        content = _encode_receipts(receipts)
        self.receipts_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = self.receipts_path.with_suffix(".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.replace(temporary, self.receipts_path)
        os.chmod(self.receipts_path, 0o600)

    async def create(self, workout: Workout, planned_date: date, confirm: bool) -> dict:
        if not confirm:
            raise ValueError("Mutation refused: set confirm=true")
        content = None
        key = None
        async with self._create_lock:
            receipts = self._receipts()
            legacy_key = None
            if not any(
                getattr(step, "hr_low", None) is not None
                or (
                    isinstance(step, Intervals)
                    and any(value is not None for value in (step.on_hr_low, step.on_hr_high, step.off_hr_low, step.off_hr_high))
                )
                for step in workout.steps
            ):
                legacy_content = render_zwo(workout)
                legacy_key = hashlib.sha256(planned_date.isoformat().encode() + b"\0" + legacy_content).hexdigest()
            if legacy_key is not None and legacy_key in receipts:
                # Preserve pre-FIT receipts before attempting FIT rendering.
                return {**receipts[legacy_key], "idempotent_replay": True}
            content = render_fit(workout)
            key = hashlib.sha256(planned_date.isoformat().encode() + b"\0" + content).hexdigest()
            if key in receipts:
                return {**receipts[key], "idempotent_replay": True}
            result = await self.api.create_workout(content, planned_date)
            receipts[key] = result
            try:
                self._save_receipts(receipts)
            except (OSError, TypeError, ValueError, RecursionError) as exc:
                raise RuntimeError(
                    "Hammerhead reported success, but the workout receipt could not be recorded; "
                    "check Hammerhead before retrying to avoid a duplicate"
                ) from exc
            return result

    async def update(self, workout_id: str, workout: Workout, planned_date: date, confirm: bool) -> dict:
        if not confirm:
            raise ValueError("Mutation refused: set confirm=true")
        path_id = _workout_path_id(workout_id)
        return await self.api.update_workout(path_id, render_fit(workout), planned_date)

    async def delete(self, workout_id: str, confirm: bool) -> dict:
        if not confirm:
            raise ValueError("Mutation refused: set confirm=true")
        path_id = _workout_path_id(workout_id)
        return await self.api.delete_workout(path_id)


def build_app(settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
    settings.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    http = httpx.AsyncClient(transport=transport, timeout=30.0)
    oauth = OAuthManager(settings.client_id, settings.client_secret, settings.redirect_uri, TokenStore(settings.data_dir / "tokens.json"), http)
    service = Service(HammerheadClient(oauth), oauth, settings.data_dir / "create-receipts.json")
    mcp = FastMCP("Hammerhead Karoo", instructions="Create and manage Karoo structured workouts. There is no workout list/read API.", host=settings.host, port=settings.port, streamable_http_path="/mcp", stateless_http=True, json_response=True)

    @mcp.tool()
    def hammerhead_auth_status() -> dict:
        """Return whether a local Hammerhead OAuth token exists."""
        return service.auth_status()

    @mcp.tool()
    def hammerhead_authorization_url() -> dict:
        """Generate a Hammerhead OAuth URL with a one-time state value."""
        return service.authorization_url()

    @mcp.tool()
    async def hammerhead_create_workout(workout: Workout, planned_date: date, confirm: bool = False) -> dict:
        """Upload a FIT workout. Requires confirm=true; exact duplicates replay locally."""
        return await service.create(workout, planned_date, confirm)

    @mcp.tool()
    async def hammerhead_update_workout(workout_id: str, workout: Workout, planned_date: date, confirm: bool = False) -> dict:
        """Replace and/or reschedule a workout. Requires confirm=true."""
        return await service.update(workout_id, workout, planned_date, confirm)

    @mcp.tool()
    async def hammerhead_delete_workout(workout_id: str, confirm: bool = False) -> dict:
        """Delete a workout by known ID. Requires confirm=true."""
        return await service.delete(workout_id, confirm)

    @mcp.custom_route("/health", methods=["GET"])
    async def health(_: Request):
        return JSONResponse({"status": "ok"})

    @mcp.custom_route("/oauth/callback", methods=["GET"])
    async def oauth_callback(request: Request):
        error = request.query_params.get("error")
        if error:
            return PlainTextResponse(f"Authorization failed: {error}", status_code=400)
        code = request.query_params.get("code")
        state = request.query_params.get("state")
        if not code or not state:
            return PlainTextResponse("Missing code or state", status_code=400)
        try:
            await oauth.exchange_code(code, state)
        except OAuthError as exc:
            return PlainTextResponse(str(exc), status_code=400)
        return PlainTextResponse(
            "Hammerhead authorization complete. You may close this window.",
            headers={"Cache-Control": "no-store"},
        )

    app = mcp.streamable_http_app()

    class MCPBearerAuthMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: Request, call_next):
            if request.url.path == "/mcp" or request.url.path.startswith("/mcp/"):
                supplied = request.headers.get("authorization", "")
                expected = f"Bearer {settings.mcp_api_key}"
                if not hmac.compare_digest(supplied, expected):
                    return JSONResponse(
                        {"error": "unauthorized"},
                        status_code=401,
                        headers={"WWW-Authenticate": "Bearer"},
                    )
            return await call_next(request)

    app.add_middleware(MCPBearerAuthMiddleware)
    app.state.mcp = mcp
    app.state.service = service
    app.state.http_client = http
    return app


def main() -> None:
    import uvicorn

    settings = Settings()  # type: ignore[call-arg]
    uvicorn.run(build_app(settings), host=settings.host, port=settings.port)
