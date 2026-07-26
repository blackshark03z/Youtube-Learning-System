from __future__ import annotations

import csv
import hashlib
import io
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from youtube_learning_system.data_manager import DataManagerService
from youtube_learning_system.data_manager.server import LearningDataManagerServer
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


class RetentionProvider(FakeProvider):
    def __init__(self, outcomes: dict[str, str]):
        super().__init__()
        self.outcomes = outcomes

    def analytics_report(self, params):
        if params["dimensions"] != "elapsedVideoTimeRatio":
            return super().analytics_report(params)
        self.calls.append(("analytics_report", dict(params)))
        video_id = params["filters"].split("==", 1)[1]
        outcome = self.outcomes.get(video_id, "COLLECTED")
        if outcome == "UNSUPPORTED":
            raise ProviderError("retention unsupported", 400, unsupported=True)
        if outcome == "FAILED":
            raise ProviderError("retention temporarily unavailable", 503, retryable=True)
        headers = [
            {"name": "elapsedVideoTimeRatio"},
            {"name": "audienceWatchRatio"},
            {"name": "relativeRetentionPerformance"},
            {"name": "startedWatching"},
            {"name": "stoppedWatching"},
            {"name": "totalSegmentImpressions"},
        ]
        if outcome == "EMPTY":
            return {"columnHeaders": headers, "rows": []}
        if outcome == "ZERO_VALUES":
            return {"columnHeaders": headers, "rows": [[0.0, 0.0, 0.0, 0, 0, 0]]}
        return {"columnHeaders": headers, "rows": [[0.5, 0.75, 0.6, 10, 5, 15]]}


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


def desktop_client_config() -> dict:
    return {
        "installed": {
            "client_id": "synthetic-client.apps.googleusercontent.com",
            "client_secret": "synthetic-client-secret",
            "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://127.0.0.1"],
        }
    }


def connected_oauth(tmp_path: Path):
    oauth, transport, opened = oauth_service(tmp_path)
    with pytest.raises(ValueError, match="OAuth client configuration required"):
        oauth.begin()
    with pytest.raises(ValueError, match="Desktop app"):
        oauth.configure_client({"type": "service_account", "private_key": "never-accepted"})
    oauth.configure_client(desktop_client_config())
    oauth.begin()
    query = parse_qs(urlparse(opened[-1]).query)
    assert query["scope"] == [" ".join((
        "https://www.googleapis.com/auth/youtube.readonly",
        "https://www.googleapis.com/auth/yt-analytics.readonly",
    ))]
    assert query["code_challenge_method"] == ["S256"]
    assert len(query["code_challenge"][0]) >= 43
    with pytest.raises(ValueError, match="state mismatch"):
        oauth.callback("wrong-state", "code")
    oauth.begin()
    state = parse_qs(urlparse(opened[-1]).query)["state"][0]
    connected = oauth.callback(state, "synthetic-code")
    assert connected["status"] == "CONNECTED"
    assert transport.exchange_forms[0]["code_verifier"]
    connection_id = connected["connection_id"]
    assert oauth.access_token(connection_id) == "ACCESS_TOKEN_SECRET"
    public_record = oauth.list_connections()[0]
    assert "credential_reference" not in public_record
    assert "ACCESS_TOKEN_SECRET" not in json.dumps(public_record)
    return oauth, transport, opened, connection_id


def collect_retention_case(
    tmp_path: Path,
    outcomes: dict[str, str],
    retention_video_limit: int | None = None,
):
    manager = DataManagerService(tmp_path / "runtime", now=lambda: NOW)
    oauth, _, _, connection_id = connected_oauth(tmp_path)
    provider = RetentionProvider(outcomes)
    live = LiveAcquisitionService(
        manager,
        oauth,
        lambda _: provider,
        now=lambda: NOW,
        sleep=lambda _: None,
    )
    live.discover_channels(connection_id)
    registered = live.register_discovered_channels(connection_id, ["UC_ALPHA"])
    studio_channel_id = registered[0]["channel"]["studio_channel_id"]
    result = live.collect(
        connection_id,
        studio_channel_id,
        "2026-07-24",
        "2026-07-25",
        ["retention"],
        request_budget=50,
        retention_video_limit=(
            len(outcomes) if retention_video_limit is None else retention_video_limit
        ),
    )
    detail = manager.dataset_detail(result["dataset"]["dataset_id"])
    dataset_dir = (
        manager.root / "datasets" / result["dataset"]["dataset_id"].replace(":", "_")
    )
    return manager, provider, live, result, detail, dataset_dir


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
    oauth, _, opened = oauth_service(tmp_path)
    oauth.configure_client(desktop_client_config())
    oauth.begin()
    oauth.monotonic = lambda: 1000.0
    state = parse_qs(urlparse(opened[-1]).query)["state"][0]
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


def test_empty_retention_response_is_unavailable_and_traceable(tmp_path: Path) -> None:
    manager, _, live, result, detail, dataset_dir = collect_retention_case(
        tmp_path, {"alpha_v1": "EMPTY"},
    )

    status = live.job_status(result["job_id"])
    assert status["reports"]["retention:alpha_v1"] == {
        "status": "UNAVAILABLE",
        "row_count": 0,
    }
    assert detail["coverage"]["collected_data_categories"] == []
    assert detail["coverage"]["unavailable_data_categories"] == ["retention"]
    availability = detail["coverage"]["metric_availability"][0]
    assert availability == {
        "category": "retention",
        "status": "UNAVAILABLE",
        "zero_value_count": 0,
    }
    assert detail["manifest"]["row_count"] == 0
    assert detail["manifest"]["missing_data"] == [{
        "category": "retention",
        "status": "UNAVAILABLE",
        "reason": "EMPTY_OFFICIAL_RESPONSE (video_id=alpha_v1)",
    }]

    missing_rows = list(csv.DictReader(
        io.StringIO((dataset_dir / "normalized" / "missing_data.csv").read_text(encoding="utf-8"))
    ))
    assert missing_rows == [{
        "category": "retention",
        "status": "UNAVAILABLE",
        "video_id": "alpha_v1",
        "reason": "EMPTY_OFFICIAL_RESPONSE (video_id=alpha_v1)",
    }]
    assert (
        dataset_dir / "normalized" / "retention" / "alpha_v1.csv"
    ).read_text(encoding="utf-8") == "row_status\nUNAVAILABLE\n"
    manager.contracts.validate("coverage_report", detail["coverage"])
    manager.contracts.validate("dataset_manifest", detail["manifest"])


def test_multiple_empty_retention_responses_make_category_unavailable(tmp_path: Path) -> None:
    _, _, _, _, detail, _ = collect_retention_case(
        tmp_path,
        {"alpha_v1": "EMPTY", "alpha_v2": "EMPTY"},
    )

    assert detail["coverage"]["collected_data_categories"] == []
    assert detail["coverage"]["unavailable_data_categories"] == ["retention"]
    assert len(detail["manifest"]["missing_data"]) == 2
    summary = next(
        item for item in detail["coverage"]["warnings"]
        if item.startswith("retention attempts:")
    )
    assert "attempted=2" in summary
    assert "collected=0" in summary
    assert "unavailable=2" in summary
    assert "video_ids=alpha_v1,alpha_v2" in summary


def test_live_collection_job_history_links_partial_result_safely(tmp_path: Path) -> None:
    manager, _, _, result, detail, _ = collect_retention_case(
        tmp_path,
        {"alpha_v1": "EMPTY", "alpha_v2": "EMPTY"},
    )

    jobs = manager.list_collection_jobs()

    assert len(jobs) == 1
    assert jobs[0]["channel"]["display_name"] == "Alpha Live"
    assert jobs[0]["collection_type"] == "LIVE"
    assert jobs[0]["status"] == "PARTIAL"
    assert jobs[0]["requested_categories"] == ["retention"]
    assert jobs[0]["request_count"] == result["request_count"]
    assert jobs[0]["retry_count"] == 0
    assert jobs[0]["result_dataset"] == {
        "dataset_id": detail["manifest"]["dataset_id"],
        "exists": True,
    }
    assert jobs[0]["partial_resumable_state"] == "PARTIAL_FINALIZED"
    assert jobs[0]["resumable"] is False
    assert jobs[0]["failure_summary"] == "retention"
    serialized = json.dumps(jobs[0])
    assert str(manager.root) not in serialized
    assert "credential" not in serialized.casefold()


def test_unpublished_partial_live_job_is_visible_as_resumable(tmp_path: Path) -> None:
    manager = DataManagerService(tmp_path / "runtime", now=lambda: NOW)
    oauth, _, _, connection_id = connected_oauth(tmp_path)
    provider = FakeProvider()
    live = LiveAcquisitionService(
        manager,
        oauth,
        lambda _: provider,
        now=lambda: NOW,
        sleep=lambda _: None,
    )
    live.discover_channels(connection_id)
    registered = live.register_discovered_channels(connection_id, ["UC_ALPHA"])
    partial = live.collect(
        connection_id,
        registered[0]["channel"]["studio_channel_id"],
        "2026-07-24",
        "2026-07-25",
        ["daily_metrics"],
        request_budget=1,
    )

    assert partial["dataset"] is None
    job = manager.list_collection_jobs()[0]
    assert job["technical_job_id"] == partial["job_id"]
    assert job["status"] == "PARTIAL"
    assert job["partial_resumable_state"] == "RESUMABLE"
    assert job["resumable"] is True
    assert job["recovery_state"] == "REQUEST_BUDGET_EXHAUSTED"
    assert job["result_dataset"] == {
        "dataset_id": None,
        "exists": False,
    }


def test_empty_retention_is_owner_readable_offline_on_desktop_and_mobile(tmp_path: Path) -> None:
    browser_api = pytest.importorskip("playwright.sync_api")
    manager, _, _, _, _, _ = collect_retention_case(
        tmp_path,
        {"alpha_v1": "EMPTY", "alpha_v2": "EMPTY"},
    )
    server = LearningDataManagerServer(("127.0.0.1", 0), manager)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    console_errors: list[str] = []
    external_requests: list[str] = []
    try:
        with browser_api.sync_playwright() as runner:
            browser = runner.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1600, "height": 900})
            page.on(
                "console",
                lambda message: console_errors.append(message.text)
                if message.type == "error" else None,
            )
            page.on(
                "request",
                lambda request: external_requests.append(request.url)
                if not request.url.startswith(base) else None,
            )
            page.goto(base, wait_until="networkidle")
            page.get_by_role("button", name="Collection History", exact=True).click()
            page.get_by_role("heading", name="Collection History").wait_for()
            job_card = page.locator("[data-job-card]")
            assert job_card.count() == 1
            assert job_card.get_by_text("Live", exact=True).is_visible()
            assert job_card.get_by_text("Partial", exact=True).is_visible()
            assert job_card.get_by_text("Partial result finalized", exact=True).is_visible()
            assert job_card.get_by_text("Requests").is_visible()
            assert job_card.get_by_text("Retries").is_visible()
            assert job_card.get_by_text("retention", exact=True).is_visible()
            audit = job_card.get_by_text("Audit details", exact=True)
            assert audit.is_visible()
            job_card.get_by_role("button", name="View dataset", exact=True).click()
            page.get_by_role("heading", name="Dataset detail").wait_for()
            assert page.locator("#dataset-detail").get_by_text("retention", exact=True).is_visible()
            notes = page.locator("#dataset-detail").get_by_text(
                "retention attempts:", exact=False,
            ).text_content()
            assert "attempted=2" in notes
            assert "collected=0" in notes
            assert "unavailable=2" in notes
            assert page.evaluate(
                "() => document.documentElement.scrollWidth <= document.documentElement.clientWidth"
            )
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.locator("#dataset-detail").is_visible()
            assert page.evaluate(
                "() => document.documentElement.scrollWidth <= document.documentElement.clientWidth"
            )
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert console_errors == []
    assert external_requests == []


def test_collected_and_empty_retention_responses_make_category_partial(tmp_path: Path) -> None:
    _, _, _, _, detail, dataset_dir = collect_retention_case(
        tmp_path,
        {"alpha_v1": "COLLECTED", "alpha_v2": "EMPTY"},
    )

    assert detail["coverage"]["collected_data_categories"] == []
    assert detail["coverage"]["unavailable_data_categories"] == ["retention"]
    partial = detail["coverage"]["partial_collections"]
    assert len(partial) == 1
    assert partial[0]["category"] == "retention"
    assert "attempted=2" in partial[0]["reason"]
    assert "collected=1" in partial[0]["reason"]
    assert "unavailable=1" in partial[0]["reason"]
    assert len(detail["manifest"]["missing_data"]) == 1
    assert (dataset_dir / "normalized" / "retention" / "alpha_v1.csv").is_file()
    assert (
        dataset_dir / "normalized" / "retention" / "alpha_v2.csv"
    ).read_text(encoding="utf-8") == "row_status\nUNAVAILABLE\n"


def test_all_collected_retention_responses_make_category_collected(tmp_path: Path) -> None:
    _, _, _, _, detail, _ = collect_retention_case(
        tmp_path,
        {"alpha_v1": "COLLECTED", "alpha_v2": "COLLECTED"},
    )

    assert detail["coverage"]["collected_data_categories"] == ["retention"]
    assert detail["coverage"]["unavailable_data_categories"] == []
    assert detail["coverage"]["unsupported_data_categories"] == []
    assert detail["coverage"]["partial_collections"] == []
    assert detail["manifest"]["missing_data"] == []


def test_unsupported_retention_reports_make_category_unsupported(tmp_path: Path) -> None:
    _, _, live, result, detail, dataset_dir = collect_retention_case(
        tmp_path,
        {"alpha_v1": "UNSUPPORTED"},
    )

    status = live.job_status(result["job_id"])
    assert status["reports"]["retention:alpha_v1"]["status"] == "UNSUPPORTED"
    assert detail["coverage"]["unsupported_data_categories"] == ["retention"]
    assert detail["coverage"]["unavailable_data_categories"] == []
    assert detail["coverage"]["partial_collections"] == []
    assert detail["manifest"]["missing_data"] == [{
        "category": "retention",
        "status": "UNSUPPORTED",
        "reason": "UNSUPPORTED_OFFICIAL_REPORT (video_id=alpha_v1)",
    }]
    assert (
        dataset_dir / "normalized" / "retention" / "alpha_v1.csv"
    ).read_text(encoding="utf-8") == "row_status\nUNSUPPORTED\n"


def test_retention_retry_exhaustion_is_failed_and_checkpoint_remains(tmp_path: Path) -> None:
    manager, _, live, result, detail, dataset_dir = collect_retention_case(
        tmp_path,
        {"alpha_v1": "FAILED"},
    )

    status = live.job_status(result["job_id"])
    assert status["reports"]["retention:alpha_v1"]["status"] == "FAILED"
    assert status["retry_count"] == 2
    assert result["status"] == "PARTIAL"
    assert detail["coverage"]["unavailable_data_categories"] == ["retention"]
    assert detail["coverage"]["partial_collections"][0]["category"] == "retention"
    checkpoint = manager.root / detail["job"]["checkpoint_reference"]
    assert checkpoint.is_file()
    checkpoint_payload = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert checkpoint_payload["reports"]["retention:alpha_v1"]["status"] == "FAILED"
    assert checkpoint_payload["reports"]["retention:alpha_v1"]["video_id"] == "alpha_v1"
    assert (
        dataset_dir / "normalized" / "retention" / "alpha_v1.csv"
    ).read_text(encoding="utf-8") == "row_status\nFAILED\n"


def test_no_eligible_retention_videos_is_not_collected(tmp_path: Path) -> None:
    _, _, _, _, detail, _ = collect_retention_case(
        tmp_path,
        {},
        retention_video_limit=0,
    )

    assert detail["coverage"]["collected_data_categories"] == []
    assert detail["coverage"]["unavailable_data_categories"] == ["retention"]
    assert detail["coverage"]["metric_availability"][0]["status"] == "UNAVAILABLE"
    assert detail["manifest"]["missing_data"] == [{
        "category": "retention",
        "status": "UNAVAILABLE",
        "reason": "NOT_REQUESTED (no eligible videos selected)",
    }]
    assert "attempted=0" in detail["coverage"]["warnings"][-1]


def test_retention_coverage_manifest_missing_csv_and_export_zip_agree(tmp_path: Path) -> None:
    manager, _, _, _, detail, dataset_dir = collect_retention_case(
        tmp_path,
        {"alpha_v1": "EMPTY", "alpha_v2": "EMPTY"},
    )
    dataset_id = detail["manifest"]["dataset_id"]
    export = manager.create_export([dataset_id])

    missing_text = (dataset_dir / "normalized" / "missing_data.csv").read_text(encoding="utf-8")
    assert missing_text.count("EMPTY_OFFICIAL_RESPONSE") == 2
    assert detail["coverage"]["unavailable_data_categories"] == ["retention"]
    assert detail["manifest"]["data_categories"] == ["catalog"]
    assert len(detail["manifest"]["missing_data"]) == 2

    with __import__("zipfile").ZipFile(export["zip_path"]) as archive:
        names = archive.namelist()
        export_coverage = json.loads(archive.read("coverage_report.json"))
        exported_missing = archive.read("missing_data.csv").decode("utf-8")
        export_manifest = json.loads(archive.read("manifest.json"))
        assert export_coverage["reports"][0]["unavailable_data_categories"] == ["retention"]
        assert exported_missing.count("EMPTY_OFFICIAL_RESPONSE") == 2
        assert len([name for name in names if name.startswith("retention/")]) == 2
        assert all(
            archive.read(name) == b"row_status\nUNAVAILABLE\n"
            for name in names if name.startswith("retention/")
        )
        manager.contracts.validate("export_manifest", export_manifest)
        payload = b"\n".join(archive.read(name) for name in names)
        assert b"ACCESS_TOKEN_SECRET" not in payload
        assert b"REFRESH_TOKEN_SECRET" not in payload


def test_valid_zero_retention_values_are_collected_not_unavailable(tmp_path: Path) -> None:
    _, _, _, _, detail, dataset_dir = collect_retention_case(
        tmp_path,
        {"alpha_v1": "ZERO_VALUES"},
    )

    assert detail["coverage"]["collected_data_categories"] == ["retention"]
    assert detail["coverage"]["unavailable_data_categories"] == []
    assert detail["manifest"]["missing_data"] == []
    retention_text = (
        dataset_dir / "normalized" / "retention" / "alpha_v1.csv"
    ).read_text(encoding="utf-8")
    assert "UNAVAILABLE" not in retention_text
    rows = list(csv.DictReader(io.StringIO(retention_text)))
    assert len(rows) == 1
    assert rows[0]["audienceWatchRatio"] == "0.0"
    assert rows[0]["startedWatching"] == "0"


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
    opened = []
    oauth = OAuthService(
        tmp_path / "runtime",
        store=store,
        transport=FakeOAuthTransport(),
        browser_open=lambda url: opened.append(url) or True,
    )
    oauth.configure_client(desktop_client_config())
    oauth.begin()
    state = parse_qs(urlparse(opened[-1]).query)["state"][0]
    connection_id = oauth.callback(state, "code")["connection_id"]
    session = Session()
    provider = GoogleYouTubeProvider(oauth, connection_id, session=session)
    assert provider.list_channels() == {"items": []}
    assert session.calls[0][0] == "https://www.googleapis.com/youtube/v3/channels"
    assert session.calls[0][1]["headers"]["Authorization"] == "Bearer ACCESS_TOKEN_SECRET"
