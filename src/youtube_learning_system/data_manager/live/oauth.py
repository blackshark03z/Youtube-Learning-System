from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

import requests

from ...common import canonical_json, stable_id, utc_iso
from ...storage import read_json, write_json
from .secret_store import InMemorySecretStore, SecretStore, WindowsCredentialStore


OAUTH_SCOPES = (
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
)
AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
REVOKE_ENDPOINT = "https://oauth2.googleapis.com/revoke"
OAUTH_CLIENT_TARGET = "YouTubeLearningSystem/OAuthClient/v1"
TOKEN_TARGET_PREFIX = "YouTubeLearningSystem/OAuthToken/"


class OAuthTransport(Protocol):
    def exchange_code(self, config: dict[str, Any], form: dict[str, str]) -> dict[str, Any]: ...
    def refresh(self, config: dict[str, Any], refresh_token: str) -> dict[str, Any]: ...
    def revoke(self, token: str) -> None: ...


class RequestsOAuthTransport:
    def __init__(self, session: requests.Session | None = None):
        self.session = session or requests.Session()

    def exchange_code(self, config: dict[str, Any], form: dict[str, str]) -> dict[str, Any]:
        response = self.session.post(
            TOKEN_ENDPOINT,
            data={**form, "client_id": config["client_id"], "client_secret": config.get("client_secret", "")},
            timeout=20,
        )
        if response.status_code >= 400:
            raise ValueError("Google OAuth token exchange failed")
        payload = response.json()
        if not isinstance(payload, dict) or "access_token" not in payload:
            raise ValueError("Google OAuth token response was incomplete")
        return payload

    def revoke(self, token: str) -> None:
        response = self.session.post(REVOKE_ENDPOINT, params={"token": token}, timeout=20)
        if response.status_code not in {200, 400}:
            raise ValueError("Google OAuth revocation failed")

    def refresh(self, config: dict[str, Any], refresh_token: str) -> dict[str, Any]:
        response = self.session.post(
            TOKEN_ENDPOINT,
            data={
                "client_id": config["client_id"],
                "client_secret": config.get("client_secret", ""),
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=20,
        )
        if response.status_code >= 400:
            raise ValueError("Google OAuth token refresh failed")
        payload = response.json()
        if not isinstance(payload, dict) or "access_token" not in payload:
            raise ValueError("Google OAuth refresh response was incomplete")
        return payload


@dataclass
class OAuthSession:
    state: str
    verifier: str
    created_at: float
    redirect_uri: str


class OAuthService:
    def __init__(
        self,
        runtime_root: Path | str,
        port: int = 8767,
        store: SecretStore | None = None,
        transport: OAuthTransport | None = None,
        browser_open: Callable[[str], bool] | None = None,
        now: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] | None = None,
    ):
        self.root = Path(runtime_root).resolve()
        self.port = port
        self.store = store or WindowsCredentialStore()
        self.transport = transport or RequestsOAuthTransport()
        self.browser_open = browser_open or webbrowser.open
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.monotonic = monotonic or time.monotonic
        self.sessions: dict[str, OAuthSession] = {}
        self.connections_path = self.root / "registry" / "oauth_connections.json"

    def _connections(self) -> dict[str, Any]:
        if not self.connections_path.exists():
            return {"schema_name": "owned_live_connections", "schema_version": "1.0.0", "connections": []}
        return read_json(self.connections_path)

    def _timestamp(self) -> str:
        return utc_iso(self.now())

    @staticmethod
    def _client_config(payload: dict[str, Any]) -> dict[str, Any]:
        config = payload.get("installed") or payload.get("web") or payload
        if not isinstance(config, dict):
            raise ValueError("OAuth client configuration required")
        client_id = str(config.get("client_id", "")).strip()
        client_secret = str(config.get("client_secret", ""))
        if not client_id:
            raise ValueError("OAuth client configuration required")
        auth_uri = str(config.get("auth_uri", AUTH_ENDPOINT))
        token_uri = str(config.get("token_uri", TOKEN_ENDPOINT))
        if auth_uri != AUTH_ENDPOINT or token_uri != TOKEN_ENDPOINT:
            raise ValueError("only official Google OAuth endpoints are supported")
        redirects = config.get("redirect_uris", [])
        if redirects and not any(
            str(item).startswith("http://127.0.0.1")
            or str(item).startswith("http://localhost")
            for item in redirects
        ):
            raise ValueError("OAuth client must support a loopback redirect")
        return {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": auth_uri,
            "token_uri": token_uri,
        }

    def configure_client(self, payload: dict[str, Any]) -> dict[str, Any]:
        config = self._client_config(payload)
        self.store.set_json(OAUTH_CLIENT_TARGET, config)
        return {
            "configured": True,
            "client_id": config["client_id"],
            "scopes": list(OAUTH_SCOPES),
            "credential_reference": OAUTH_CLIENT_TARGET,
        }

    def client_status(self) -> dict[str, Any]:
        config = self.store.get_json(OAUTH_CLIENT_TARGET)
        return {
            "configured": bool(config),
            "client_id": config.get("client_id") if config else None,
            "scopes": list(OAUTH_SCOPES),
            "credential_reference": OAUTH_CLIENT_TARGET if config else None,
        }

    @staticmethod
    def _challenge(verifier: str) -> str:
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")

    def begin(self) -> dict[str, Any]:
        config = self.store.get_json(OAUTH_CLIENT_TARGET)
        if not config:
            raise ValueError("OAuth client configuration required")
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)[:96]
        redirect_uri = f"http://127.0.0.1:{self.port}/oauth/callback"
        self.sessions[state] = OAuthSession(state, verifier, self.monotonic(), redirect_uri)
        query = urllib.parse.urlencode({
            "client_id": config["client_id"],
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(OAUTH_SCOPES),
            "access_type": "offline",
            "include_granted_scopes": "true",
            "prompt": "consent",
            "state": state,
            "code_challenge": self._challenge(verifier),
            "code_challenge_method": "S256",
        })
        url = f"{AUTH_ENDPOINT}?{query}"
        self.browser_open(url)
        return {"status": "AWAITING_OWNER_CONSENT", "authorization_url": url, "expires_in_seconds": 300}

    def cancel(self, state: str | None = None) -> dict[str, Any]:
        if state:
            self.sessions.pop(state, None)
        else:
            self.sessions.clear()
        return {"status": "CANCELLED"}

    def callback(self, state: str, code: str | None = None, error: str | None = None) -> dict[str, Any]:
        session = self.sessions.pop(state, None)
        if session is None:
            raise ValueError("OAuth state mismatch")
        if not hmac.compare_digest(session.state, state):
            raise ValueError("OAuth state mismatch")
        if self.monotonic() - session.created_at > 300:
            raise ValueError("OAuth callback timed out")
        if error:
            raise ValueError("Google OAuth consent was not completed")
        if not code:
            raise ValueError("OAuth callback code is missing")
        config = self.store.get_json(OAUTH_CLIENT_TARGET)
        if not config:
            raise ValueError("OAuth client configuration required")
        tokens = self.transport.exchange_code(config, {
            "code": code,
            "redirect_uri": session.redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": session.verifier,
        })
        refresh_token = str(tokens.get("refresh_token", "")).strip()
        if not refresh_token:
            raise ValueError("Google did not return a refresh token; reconnect with consent")
        connection_id = stable_id("oauth_connection", secrets.token_urlsafe(24))
        target = TOKEN_TARGET_PREFIX + connection_id.replace(":", "_")
        self.store.set_json(target, tokens)
        timestamp = self._timestamp()
        connections = self._connections()
        connections["connections"].append({
            "connection_id": connection_id,
            "connection_type": "OWNED_AUTHORIZED",
            "authorization_classification": "READ_ONLY_AUTHORIZED",
            "credential_reference": target,
            "granted_scopes": list(OAUTH_SCOPES),
            "status": "ACTIVE",
            "created_at": timestamp,
            "connected_at": timestamp,
            "last_validated_at": None,
            "revoked_at": None,
            "account_display_name": None,
            "discovered_channels": [],
        })
        write_json(self.connections_path, connections)
        return {
            "status": "CONNECTED",
            "connection_id": connection_id,
            "granted_scopes": list(OAUTH_SCOPES),
        }

    def list_connections(self) -> list[dict[str, Any]]:
        records = self._connections()["connections"]
        return [{key: value for key, value in item.items() if key != "credential_reference"} for item in records]

    def connection(self, connection_id: str) -> dict[str, Any]:
        for item in self._connections()["connections"]:
            if item["connection_id"] == connection_id:
                return item
        raise ValueError("OAuth connection was not found")

    def access_token(self, connection_id: str) -> str:
        connection = self.connection(connection_id)
        if connection["status"] != "ACTIVE":
            raise ValueError("OAuth connection is not active")
        tokens = self.store.get_json(connection["credential_reference"])
        if not tokens or not tokens.get("access_token"):
            raise ValueError("OAuth token is unavailable; reconnect required")
        return str(tokens["access_token"])

    def refresh_access_token(self, connection_id: str) -> str:
        connection = self.connection(connection_id)
        tokens = self.store.get_json(connection["credential_reference"])
        config = self.store.get_json(OAUTH_CLIENT_TARGET)
        if not tokens or not tokens.get("refresh_token") or not config:
            raise ValueError("OAuth refresh material is unavailable; reconnect required")
        refreshed = self.transport.refresh(config, str(tokens["refresh_token"]))
        refreshed.setdefault("refresh_token", tokens["refresh_token"])
        self.store.set_json(connection["credential_reference"], refreshed)
        return str(refreshed["access_token"])

    def disconnect(self, connection_id: str, revoke_google: bool = False) -> dict[str, Any]:
        connections = self._connections()
        for item in connections["connections"]:
            if item["connection_id"] != connection_id:
                continue
            tokens = self.store.get_json(item["credential_reference"])
            if revoke_google and tokens:
                token = str(tokens.get("refresh_token") or tokens.get("access_token") or "")
                if token:
                    self.transport.revoke(token)
            self.store.delete(item["credential_reference"])
            item["status"] = "REVOKED" if revoke_google else "DISABLED"
            item["revoked_at"] = self._timestamp()
            write_json(self.connections_path, connections)
            return {"status": item["status"], "connection_id": connection_id}
        raise ValueError("OAuth connection was not found")
