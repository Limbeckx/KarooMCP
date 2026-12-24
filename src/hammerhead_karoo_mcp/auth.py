"""OAuth2 and private token persistence."""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx

AUTH_BASE = "https://api.hammerhead.io/v1/auth"


class OAuthError(RuntimeError):
    pass


class TokenStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict | None:
        if not self.path.exists():
            return None
        return json.loads(self.path.read_text())

    def save(self, token: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        payload = dict(token)
        if "expires_in" in payload:
            payload["expires_at"] = time.time() + int(payload["expires_in"])
        temporary_name = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent,
                prefix=f".{self.path.name}.", delete=False,
            ) as handle:
                temporary_name = handle.name
                os.fchmod(handle.fileno(), 0o600)
                json.dump(payload, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_name, self.path)
            temporary_name = None
        finally:
            if temporary_name is not None:
                Path(temporary_name).unlink(missing_ok=True)


class OAuthManager:
    def __init__(self, client_id: str, client_secret: str, redirect_uri: str, token_store: TokenStore, http_client: httpx.AsyncClient):
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.token_store = token_store
        self.http_client = http_client
        self._states: set[str] = set()
        self._token_lock = asyncio.Lock()

    def authorization_url(self) -> str:
        state = secrets.token_urlsafe(32)
        self._states.add(state)
        query = urlencode({"response_type": "code", "client_id": self.client_id, "redirect_uri": self.redirect_uri, "scope": "workout:write", "state": state})
        return f"{AUTH_BASE}/oauth/authorize?{query}"

    def consume_state(self, state: str) -> bool:
        if state not in self._states:
            return False
        self._states.remove(state)
        return True

    async def exchange_code(self, code: str, state: str) -> dict:
        if not self.consume_state(state):
            raise OAuthError("Invalid, expired, or already-used OAuth state")
        async with self._token_lock:
            token = await self._token_request({
                "grant_type": "authorization_code",
                "code": code,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "redirect_uri": self.redirect_uri,
            })
            self.token_store.save(token)
            return token

    async def access_token(self) -> str:
        async with self._token_lock:
            token = self.token_store.load()
            if not token:
                raise OAuthError("Not authorized; request an authorization URL first")
            if float(token.get("expires_at", 0)) <= time.time() + 30:
                refresh_token = token.get("refresh_token")
                if not refresh_token:
                    raise OAuthError("Access token expired and no refresh token is available")
                refreshed = await self._token_request({
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                })
                refreshed.setdefault("refresh_token", refresh_token)
                self.token_store.save(refreshed)
                token = refreshed
            return str(token["access_token"])

    async def _token_request(self, form: dict[str, str]) -> dict:
        response = await self.http_client.post(f"{AUTH_BASE}/oauth/token", data=form)
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise OAuthError(f"Hammerhead token request failed ({response.status_code})") from exc
        payload = response.json()
        if "access_token" not in payload:
            raise OAuthError("Hammerhead token response omitted access_token")
        return payload
