from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from youtube_learning_system.data_manager import DataManagerService
from youtube_learning_system.data_manager.live.oauth import OAuthService
from youtube_learning_system.data_manager.live.provider import (
    GoogleYouTubeProvider,
    ProviderError,
)
from youtube_learning_system.data_manager.live.secret_store import InMemorySecretStore
from youtube_learning_system.data_manager.live.service import LiveAcquisitionService


NOW = datetime(2026, 7, 26, 12, 0, tzinfo=timezone.utc)


class FakeOAuthTransport:
    def __init__(self):
        self.exchange_forms: list[dict[str, str]] = []
        self.revoked: list[str] = []

    def exchange_code(self, config, form):
        self.exchange_forms.append(dict(form))
        return {"access_token": "ACCESS_TOKEN_SECRET", "refresh_token": "REFRESH_TOKEN_SECRET", "expires_in": 3600}

    def refresh(self, config, refresh_token):
        return {"access_token": "REFRESHED_ACCESS_TOKEN", "expires_in": 3600}

    def revoke(self, token):
        self.revoked.append(token)


class FakeProvider:
    def __init__(self, retry_playlist_once: bool = False):
        self.calls: list[tuple[str, dict]] = []
        self.retry_playlist_once = retry_playlist_once
        self.playlist_failed = False
        self.channels = [
            self._channel("UC_ALPHA", "Alpha Live", "uploads_alpha"),
            self._channel("UC_BETA", "Beta Live", "uploads_beta"),
        ]
        self.videos = {
            "alpha_v1": self._video("alpha_v1", "Alpha One"),
            "alpha_v2": self._video("alpha_v2", "Alpha Two"),
            "alpha_v3": self._video("alpha_v3", "Alpha Three"),
            "beta_v1": self._video("beta_v1", "Beta One"),
            "beta_v2": self._video("beta_v2", "Beta Two"),
            "beta_v3": self._video("beta_v3", "Beta Three"),
        }

    @staticmethod
    def _channel(channel_id, title, uploads):
        return {
            "id": channel_id,
            "snippet": {"title": title, "description": "Synthetic owned channel"},
            "contentDetails": {"relatedPlaylists": {"uploads": uploads}},
            "statistics": {"videoCount": "3"},
            "status": {"privacyStatus": "public"},
        }

    @staticmethod
    def _video(video_id, title):
        return {
            "id": video_id,
            "snippet": {
                "title": title,
                "description": "Synthetic video",
                "publishedAt": "2026-07-24T00:00:00Z",
                "categoryId": "22",
                "thumbnails": {"default": {"url": f"https://img.example/{video_id}.jpg"}},
            },
            "contentDetails": {"duration": "PT3M"},
            "statistics": {"viewCount": "100"},
            "status": {"privacyStatus": "public"},
        }

    def list_channels(self, page_token=None):
        self.calls.append(("list_channels", {"page_token": page_token}))
        if page_token is None:
            return {"items": [self.channels[0]], "nextPageToken": "channels-2"}
        return {"items": [self.channels[1]]}

    def channel_details(self, channel_id):
        self.calls.append(("channel_details", {"channel_id": channel_id}))
        return {"items": [next(item for item in self.channels if item["id"] == channel_id)]}

    def list_uploads(self, playlist_id, page_token=None):
        self.calls.append(("list_uploads", {"playlist_id": playlist_id, "page_token": page_token}))
        if self.retry_playlist_once and not self.playlist_failed:
            self.playlist_failed = True
            raise ProviderError("temporary", 503, retryable=True)
        prefix = "beta" if playlist_id == "uploads_beta" else "alpha"
        if page_token is None:
            return {
                "items": [
                    {"contentDetails": {"videoId": f"{prefix}_v1"}},
                    {"contentDetails": {"videoId": f"{prefix}_v2"}},
                ],
                "nextPageToken": "uploads-2",
            }
        return {"items": [{"contentDetails": {"videoId": f"{prefix}_v3"}}]}

    def video_details(self, video_ids):
        self.calls.append(("video_details", {"video_ids": list(video_ids)}))
        return {"items": [self.videos[video_id] for video_id in video_ids]}

    def analytics_report(self, params):
        self.calls.append(("analytics_report", dict(params)))
        dimensions = params["dimensions"]
        if dimensions == "day,video":
            if params.get("pageToken") is None:
                return {
                    "columnHeaders": [{"name": "day"}, {"name": "video"}, {"name": "views"}, {"name": "likes"}],
                    "rows": [["2026-07-24", "alpha_v1", 0, 2]],
                    "nextPageToken": "daily-2",
                }
            return {
                "columnHeaders": [{"name": "day"}, {"name": "video"}, {"name": "views"}, {"name": "likes"}],
                "rows": [["2026-07-25", "alpha_v2", 25, 3]],
            }
        if dimensions == "insightTrafficSourceType":
            raise ProviderError("not supported for synthetic account", 403, unsupported=True)
        if dimensions == "elapsedVideoTimeRatio":
            return {
                "columnHeaders": [{"name": "elapsedVideoTimeRatio"}, {"name": "audienceWatchRatio"}],
                "rows": [[0.5, 0.75]],
            }
        return {
            "columnHeaders": [{"name": dimensions}, {"name": "views"}],
            "rows": [["synthetic", 100]],
        }


def oauth_service(tmp_path: Path):
    transport = FakeOAuthTransport()
    opened: list[str] = []
    oauth = OAuthService(
        tmp_path / "runtime",
        store=InMemorySecretStore(),
        transport=transport,
        browser_open=lambda url: opened.append(url) or True,
        now=lambda: NOW,
        monotonic=lambda: 100.0,
    )
    return oauth, transport, opened


def connected_oauth(tmp_path: Path):
    oauth, transport, opened = oauth_service(tmp_path)
    with pytest.raises(ValueError, match="OAuth client configuration required"):
        oauth.begin()
    with pytest.raises(ValueError, match="OAuth client configuration required"):
        oauth.configure_client({"type": "service_account", "private_key": "never-accepted"})
    oauth.configure_client({
        "installed": {
            "client_id": "synthetic-client.apps.googleusercontent.com",
            "client_secret": "synthetic-client-secret",
            "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://127.0.0.1"],
        }
    })
    started = oauth.begin()
    query = parse_qs(urlparse(started["authorization_url"]).query)
    assert query["scope"] == [" ".join((
        "https://www.googleapis.com/auth/youtube.readonly",
        "https://www.googleapis.com/auth/yt-analytics.readonly",
    ))]
    assert query["code_challenge_method"] == ["S256"]
    assert len(query["code_challenge"][0]) >= 43
    with pytest.raises(ValueError, match="state mismatch"):
        oauth.callback("wrong-state", "code")
    started = oauth.begin()
    state = parse_qs(urlparse(started["authorization_url"]).query)["state"][0]
    connected = oauth.callback(state, "synthetic-code")
    assert connected["status"] == "CONNECTED"
    assert transport.exchange_forms[0]["code_verifier"]
    connection_id = connected["connection_id"]
    assert oauth.access_token(connection_id) == "ACCESS_TOKEN_SECRET"
    public_record = oauth.list_connections()[0]
    assert "credential_reference" not in public_record
    assert "ACCESS_TOKEN_SECRET" not in json.dumps(public_record)
    return oauth, transport, opened, connection_id


def test_oauth_pkce_state_timeout_cancel_secure_reference_and_revoke(tmp_path: Path) -> None:
    oauth, transport, opened, connection_id = connected_oauth(tmp_path)
    assert len(opened) == 2
    assert oauth.disconnect(connection_id, revoke_google=True)["status"] == "REVOKED"
    assert transport.revoked == ["REFRESH_TOKEN_SECRET"]
    assert oauth.list_connections()[0]["status"] == "REVOKED"
    connections_text = (tmp_path / "runtime" / "registry" / "oauth_connections.json").read_text(encoding="utf-8")
    assert "ACCESS_TOKEN_SECRET" not in connections_text
    assert "REFRESH_TOKEN_SECRET" not in connections_text


def test_oauth_timeout_and_cancel_are_fail_closed(tmp_path: Path) -> None:
    oauth, _, _ = oauth_service(tmp_path)
    oauth.configure_client({"client_id": "client", "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth", "token_uri": "https://oauth2.googleapis.com/token"})
    started = oauth.begin()
    oauth.monotonic = lambda: 1000.0
    state = parse_qs(urlparse(started["authorization_url"]).query)["state"][0]
    with pytest.raises(ValueError, match="timed out"):
        oauth.callback(state, "code")
    assert oauth.cancel()["status"] == "CANCELLED"


def test_live_discovery_collection_partial_coverage_checkpoint_retry_and_export(tmp_path: Path) -> None:
    manager = DataManagerService(tmp_path / "runtime", now=lambda: NOW)
    oauth, transport, _, connection_id = connected_oauth(tmp_path)
    provider = FakeProvider(retry_playlist_once=True)
    live = LiveAcquisitionService(
        manager,
        oauth,
        lambda requested: provider,
        now=lambda: NOW,
        sleep=lambda _: None,
    )
    discovery = live.discover_channels(connection_id, request_budget=10)
    assert [item["channel_id"] for item in discovery["channels"]] == ["UC_ALPHA", "UC_BETA"]
    registered = live.register_discovered_channels(connection_id, ["UC_ALPHA", "UC_BETA"])
    alpha = next(item for item in registered if item["channel"]["external_youtube_channel_id"] == "UC_ALPHA")
    result = live.collect(
        connection_id,
        alpha["channel"]["studio_channel_id"],
        "2026-07-24",
        "2026-07-25",
        ["daily_metrics", "traffic_sources", "retention"],
        request_budget=30,
        retention_video_limit=2,
    )
    assert result["status"] == "PARTIAL"
    assert result["dataset"]["data_access_classification"] == "OWNED_AUTHORIZED"
    assert result["request_count"] <= 30
    assert result["retry_count"] == 1
    detail = manager.dataset_detail(result["dataset"]["dataset_id"])
    manager.contracts.validate("dataset_manifest", detail["manifest"])
    manager.contracts.validate("coverage_report", detail["coverage"])
    manager.contracts.validate("collection_job_record", detail["job"])
    assert "traffic_sources" in detail["coverage"]["unsupported_data_categories"]
    assert detail["coverage"]["collected_data_categories"] == ["daily_metrics", "retention"]
    assert detail["execution"]["credential_material_exported"] is False
    checkpoint = manager.root / detail["job"]["checkpoint_reference"]
    assert checkpoint.is_file()
    assert detail["source_descriptor"]["data_access_classification"] == "OWNED_AUTHORIZED"
    export = manager.create_export([result["dataset"]["dataset_id"]])
    with __import__("zipfile").ZipFile(export["zip_path"]) as archive:
        names = archive.namelist()
        assert any(name.startswith("retention/") for name in names)
        assert b"ACCESS_TOKEN_SECRET" not in b"\n".join(archive.read(name) for name in names)
        manifest = json.loads(archive.read("manifest.json"))
        manager.contracts.validate("export_manifest", manifest)
    assert any(name == "video_details" for name, _ in provider.calls)


def test_budget_stop_resume_and_incremental_parent_lineage(tmp_path: Path) -> None:
    manager = DataManagerService(tmp_path / "runtime", now=lambda: NOW)
    oauth, _, _, connection_id = connected_oauth(tmp_path)
    provider = FakeProvider()
    live = LiveAcquisitionService(manager, oauth, lambda _: provider, now=lambda: NOW, sleep=lambda _: None)
    live.discover_channels(connection_id)
    registered = live.register_discovered_channels(connection_id, ["UC_ALPHA"])
    alpha = registered[0]["channel"]["studio_channel_id"]
    partial = live.collect(
        connection_id, alpha, "2026-07-24", "2026-07-25", ["daily_metrics"],
        request_budget=1,
    )
    assert partial["status"] == "PARTIAL"
    assert partial["dataset"] is None
    resumed = live.collect(
        connection_id, alpha, "2026-07-24", "2026-07-25", ["daily_metrics"],
        request_budget=30, resume_job_id=partial["job_id"],
    )
    assert resumed["dataset"]
    incremental = live.collect(
        connection_id, alpha, "2026-07-26", "2026-07-26", ["daily_metrics"],
        request_budget=30, mode="INCREMENTAL", parent_dataset_id=resumed["dataset"]["dataset_id"],
    )
    assert incremental["dataset"]["parent_dataset_id"] == resumed["dataset"]["dataset_id"]
    assert incremental["dataset"]["dataset_id"] != resumed["dataset"]["dataset_id"]


def test_two_owned_channels_produce_distinct_live_datasets_and_preserve_manual_fallback(tmp_path: Path) -> None:
    manager = DataManagerService(tmp_path / "runtime", now=lambda: NOW)
    oauth, _, _, connection_id = connected_oauth(tmp_path)
    provider = FakeProvider()
    live = LiveAcquisitionService(manager, oauth, lambda _: provider, now=lambda: NOW, sleep=lambda _: None)

    discovery = live.discover_channels(connection_id)
    registered = live.register_discovered_channels(
        connection_id,
        [item["channel_id"] for item in discovery["channels"]],
    )
    channel_ids = {
        item["channel"]["external_youtube_channel_id"]: item["channel"]["studio_channel_id"]
        for item in registered
    }
    alpha = live.collect(
        connection_id, channel_ids["UC_ALPHA"], "2026-07-24", "2026-07-25",
        ["daily_metrics"], request_budget=20,
    )["dataset"]
    beta = live.collect(
        connection_id, channel_ids["UC_BETA"], "2026-07-24", "2026-07-25",
        ["daily_metrics"], request_budget=20,
    )["dataset"]

    manual_channel = manager.register_channel("Manual fallback", "UC_MANUAL", "US", "en")
    manual_csv = (
        "youtube_channel_id,video_id,observed_date,views\n"
        "UC_MANUAL,manual_v1,2026-07-24,7\n"
    )
    preview = manager.preview_import(
        manual_channel["channel"]["studio_channel_id"], "manual.csv", manual_csv,
    )
    manual = manager.confirm_import(
        manual_channel["channel"]["studio_channel_id"], "manual.csv", manual_csv,
        preview["source_sha256"], "FULL",
    )["dataset"]

    export = manager.create_export([alpha["dataset_id"], beta["dataset_id"], manual["dataset_id"]])
    with __import__("zipfile").ZipFile(export["zip_path"]) as archive:
        export_manifest = json.loads(archive.read("manifest.json"))
        manager.contracts.validate("export_manifest", export_manifest)
        videos = archive.read("videos.csv").decode("utf-8")
        assert "alpha_v1" in videos and "beta_v1" in videos and "manual_v1" in videos
        payload = b"\n".join(archive.read(name) for name in archive.namelist())
        assert b"ACCESS_TOKEN_SECRET" not in payload
        assert b"REFRESH_TOKEN_SECRET" not in payload
    assert alpha["dataset_id"] != beta["dataset_id"]
    assert alpha["data_access_classification"] == "OWNED_AUTHORIZED"
    assert beta["data_access_classification"] == "OWNED_AUTHORIZED"
    assert manual["data_access_classification"] == "MANUAL_IMPORT"


def test_google_provider_uses_only_official_read_endpoints_without_network(tmp_path: Path) -> None:
    class Response:
        status_code = 200
        def json(self):
            return {"items": []}

    class Session:
        def __init__(self):
            self.calls = []
        def get(self, url, **kwargs):
            self.calls.append((url, kwargs))
            return Response()

    store = InMemorySecretStore()
    oauth = OAuthService(tmp_path / "runtime", store=store, transport=FakeOAuthTransport(), browser_open=lambda _: True)
    oauth.configure_client({"client_id": "client", "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth", "token_uri": "https://oauth2.googleapis.com/token"})
    started = oauth.begin()
    state = parse_qs(urlparse(started["authorization_url"]).query)["state"][0]
    connection_id = oauth.callback(state, "code")["connection_id"]
    session = Session()
    provider = GoogleYouTubeProvider(oauth, connection_id, session=session)
    assert provider.list_channels() == {"items": []}
    assert session.calls[0][0] == "https://www.googleapis.com/youtube/v3/channels"
    assert session.calls[0][1]["headers"]["Authorization"] == "Bearer ACCESS_TOKEN_SECRET"
