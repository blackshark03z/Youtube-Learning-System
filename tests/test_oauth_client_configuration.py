from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from youtube_learning_system.data_manager.live.oauth import (
    AUTH_ENDPOINT,
    ENDPOINT_MESSAGE,
    MISSING_FIELDS_MESSAGE,
    OAUTH_CLIENT_TARGET,
    OAuthCredentialStoreError,
    OAuthService,
    REDIRECT_MESSAGE,
    STORE_MESSAGE,
    TOKEN_ENDPOINT,
    UNSUPPORTED_CLIENT_MESSAGE,
    WEB_CLIENT_MESSAGE,
)
from youtube_learning_system.data_manager.live.secret_store import InMemorySecretStore
from youtube_learning_system.data_manager.server import LearningDataManagerServer
from youtube_learning_system.data_manager.service import DataManagerService


CLIENT_ID = "synthetic-client-configuration.apps.googleusercontent.com"
CLIENT_SECRET = "SYNTHETIC_OAUTH_CLIENT_SECRET"


def desktop_client(
    auth_uri: str = AUTH_ENDPOINT,
    token_uri: str = TOKEN_ENDPOINT,
    redirect_uris: list[str] | None = None,
) -> dict:
    return {
        "installed": {
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "auth_uri": auth_uri,
            "token_uri": token_uri,
            "redirect_uris": redirect_uris or ["http://localhost"],
        }
    }


def oauth(tmp_path: Path, store=None) -> OAuthService:
    return OAuthService(
        tmp_path / "runtime",
        store=store or InMemorySecretStore(),
        browser_open=lambda _: True,
    )


def test_current_official_desktop_client_is_accepted_without_public_identity(tmp_path: Path) -> None:
    service = oauth(tmp_path)
    result = service.configure_client(desktop_client())
    assert result == {
        "configured": True,
        "client_type": "installed",
        "scopes": [
            "https://www.googleapis.com/auth/youtube.readonly",
            "https://www.googleapis.com/auth/yt-analytics.readonly",
        ],
        "credential_reference": OAUTH_CLIENT_TARGET,
    }
    assert "client_id" not in service.client_status()
    assert CLIENT_ID not in json.dumps(result)
    assert CLIENT_SECRET not in json.dumps(result)


def test_connect_response_redacts_client_identity_while_system_browser_receives_it(tmp_path: Path) -> None:
    opened: list[str] = []
    service = OAuthService(
        tmp_path / "runtime",
        store=InMemorySecretStore(),
        browser_open=lambda url: opened.append(url) or True,
    )
    service.configure_client(desktop_client())
    result = service.begin()
    assert result == {"status": "AWAITING_OWNER_CONSENT", "expires_in_seconds": 300}
    assert CLIENT_ID not in json.dumps(result)
    assert CLIENT_SECRET not in json.dumps(result)
    assert len(opened) == 1
    assert "accounts.google.com/o/oauth2/v2/auth" in opened[0]


def test_legacy_official_endpoints_are_accepted_but_stored_canonically(tmp_path: Path) -> None:
    store = InMemorySecretStore()
    service = oauth(tmp_path, store)
    result = service.configure_client(desktop_client(
        auth_uri="https://accounts.google.com/o/oauth2/auth",
        token_uri="https://accounts.google.com/o/oauth2/token",
    ))
    stored = store.get_json(OAUTH_CLIENT_TARGET)
    assert result["configured"] is True
    assert stored["auth_uri"] == AUTH_ENDPOINT
    assert stored["token_uri"] == TOKEN_ENDPOINT
    assert "accounts.google.com/o/oauth2/auth" not in json.dumps(stored)
    assert "accounts.google.com/o/oauth2/token" not in json.dumps(stored)


def test_web_client_is_rejected_with_desktop_guidance(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Web application OAuth client") as error:
        oauth(tmp_path).configure_client({"web": desktop_client()["installed"]})
    assert str(error.value) == WEB_CLIENT_MESSAGE
    assert CLIENT_SECRET not in str(error.value)


def test_service_account_is_rejected_with_desktop_guidance(tmp_path: Path) -> None:
    with pytest.raises(ValueError) as error:
        oauth(tmp_path).configure_client({
            "type": "service_account",
            "client_id": CLIENT_ID,
            "private_key": CLIENT_SECRET,
        })
    assert str(error.value) == UNSUPPORTED_CLIENT_MESSAGE
    assert CLIENT_SECRET not in str(error.value)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("auth_uri", "https://identity.example/o/oauth2/v2/auth"),
        ("auth_uri", "https://accounts.google.com.evil.example/o/oauth2/v2/auth"),
        ("auth_uri", "http://accounts.google.com/o/oauth2/v2/auth"),
        ("auth_uri", "https://user@accounts.google.com/o/oauth2/v2/auth"),
        ("auth_uri", "https://accounts.google.com/o/oauth2/v2/auth?next=unsafe"),
        ("auth_uri", "https://accounts.google.com/o/oauth2/v2/auth#unsafe"),
        ("auth_uri", "https://accounts.google.com:444/o/oauth2/v2/auth"),
        ("auth_uri", "https://accounts.google.com/o/oauth2/v2/auth/extra"),
        ("token_uri", "https://oauth2.googleapis.com.evil.example/token"),
    ],
)
def test_non_google_or_unsafe_endpoint_variants_are_rejected(
    tmp_path: Path, field: str, value: str,
) -> None:
    payload = desktop_client()
    payload["installed"][field] = value
    with pytest.raises(ValueError) as error:
        oauth(tmp_path).configure_client(payload)
    assert str(error.value) == ENDPOINT_MESSAGE
    assert CLIENT_SECRET not in str(error.value)


@pytest.mark.parametrize(
    "redirect",
    [
        "https://localhost",
        "http://example.com",
        "http://localhost/path",
        "http://user@localhost",
        "http://localhost?query=1",
        "http://localhost#fragment",
    ],
)
def test_unsafe_redirects_are_rejected(tmp_path: Path, redirect: str) -> None:
    with pytest.raises(ValueError) as error:
        oauth(tmp_path).configure_client(desktop_client(redirect_uris=[redirect]))
    assert str(error.value) == REDIRECT_MESSAGE


@pytest.mark.parametrize(
    "payload",
    [
        {"installed": {}},
        {"installed": {"client_id": CLIENT_ID}},
        {"installed": {"client_id": "not-google", "client_secret": CLIENT_SECRET}},
        {"installed": None},
    ],
)
def test_missing_or_invalid_required_fields_are_rejected_safely(
    tmp_path: Path, payload: dict,
) -> None:
    with pytest.raises(ValueError) as error:
        oauth(tmp_path).configure_client(payload)
    assert str(error.value) in {
        MISSING_FIELDS_MESSAGE,
        "The Desktop OAuth client does not contain an official Google client identity.",
    }
    assert CLIENT_SECRET not in str(error.value)


def test_protected_store_failure_has_distinct_redacted_error(tmp_path: Path) -> None:
    class FailingStore(InMemorySecretStore):
        def set_json(self, target: str, value: dict) -> None:
            raise OSError(f"failed while handling {CLIENT_SECRET}")

    with pytest.raises(OAuthCredentialStoreError) as error:
        oauth(tmp_path, FailingStore()).configure_client(desktop_client())
    assert str(error.value) == STORE_MESSAGE
    assert CLIENT_SECRET not in str(error.value)


def test_validation_never_prints_or_persists_secret_material(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture,
) -> None:
    service = oauth(tmp_path)
    invalid = desktop_client(auth_uri="https://accounts.google.com.evil.example/o/oauth2/v2/auth")
    with pytest.raises(ValueError) as error:
        service.configure_client(invalid)
    captured = capsys.readouterr()
    combined = captured.out + captured.err + caplog.text + str(error.value)
    assert CLIENT_ID not in combined
    assert CLIENT_SECRET not in combined
    assert not (tmp_path / "runtime" / "registry").exists()


def test_malformed_request_json_is_rejected_without_echoing_body(tmp_path: Path) -> None:
    server = LearningDataManagerServer(
        ("127.0.0.1", 0),
        DataManagerService(tmp_path / "runtime"),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/api/oauth/configure",
            data=f'{{"client_config":"{CLIENT_SECRET}"'.encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request)
        response = error.value.read().decode()
        assert error.value.code == 400
        assert json.loads(response) == {"error": "Request JSON is malformed."}
        assert CLIENT_SECRET not in response
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
