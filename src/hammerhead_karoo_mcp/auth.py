"""OAuth2 and private token persistence."""
from __future__ import annotations

import asyncio
import json
import math
import os
import secrets
import tempfile
import time
from pathlib import Path
from typing import TypeGuard
from urllib.parse import urlencode

import httpx

AUTH_BASE = "https://api.hammerhead.io/v1/auth"
_STATE_TTL_SECONDS = 600
_MAX_PENDING_STATES = 128
_TOKEN_RECOVERY = "Saved Hammerhead tokens are corrupt or unreadable; reauthorize using hammerhead_authorization_url"
_TOKEN_RESPONSE_ERROR = "Hammerhead token response was invalid; reauthorize using hammerhead_authorization_url"


class OAuthError(RuntimeError):
    pass


def _is_token_string(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value.strip()) and value.isascii() and value.isprintable()


def _is_token_payload(payload: object) -> TypeGuard[dict]:
    if not isinstance(payload, dict):
        return False
    access_token = payload.get("access_token")
    if not _is_token_string(access_token) or " " in access_token:
        return False
    if "refresh_token" in payload and not _is_token_string(payload["refresh_token"]):
        return False
    expires_at = payload.get("expires_at", 0)
    expires_in = payload.get("expires_in", 0)
    # Keep accepting numeric expires_in strings as in TokenStore.save().
    if type(expires_at) not in (int, float) or type(expires_in) not in (int, float, str):
        return False
    try:
        return math.isfinite(expires_at) and math.isfinite(int(expires_in))
    except (ValueError, OverflowError):
        return False


class TokenStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict | None:
        try:
            token = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, RecursionError) as exc:
            raise OAuthError(_TOKEN_RECOVERY) from exc
        if not _is_token_payload(token):
            raise OAuthError(_TOKEN_RECOVERY)
        return token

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
        self._states: dict[str, float] = {}
        self._token_lock = asyncio.Lock()

    def _discard_expired_states(self, now: float) -> None:
        # States are stored in issuance order, with the oldest deadlines first.
        while self._states:
            state, deadline = next(iter(self._states.items()))
            if deadline > now:
                break
            del self._states[state]

    def authorization_url(self) -> str:
        now = time.monotonic()
        self._discard_expired_states(now)
        if len(self._states) >= _MAX_PENDING_STATES:
            del self._states[next(iter(self._states))]
        state = secrets.token_urlsafe(32)
        self._states[state] = now + _STATE_TTL_SECONDS
        query = urlencode({"response_type": "code", "client_id": self.client_id, "redirect_uri": self.redirect_uri, "scope": "workout:write", "state": state})
        return f"{AUTH_BASE}/oauth/authorize?{query}"

    def consume_state(self, state: str) -> bool:
        self._discard_expired_states(time.monotonic())
        return self._states.pop(state, None) is not None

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
            if token is None:
                raise OAuthError("Not authorized; request an authorization URL first")
            if token.get("expires_at", 0) <= time.time() + 30:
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
            return token["access_token"]

    async def _token_request(self, form: dict[str, str]) -> dict:
        response = await self.http_client.post(f"{AUTH_BASE}/oauth/token", data=form)
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise OAuthError(f"Hammerhead token request failed ({response.status_code})") from exc
        try:
            payload = response.json()
        except (ValueError, RecursionError) as exc:
            raise OAuthError(_TOKEN_RESPONSE_ERROR) from exc
        if not _is_token_payload(payload):
            raise OAuthError(_TOKEN_RESPONSE_ERROR)
        return payload
