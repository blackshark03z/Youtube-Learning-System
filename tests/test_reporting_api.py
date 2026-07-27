from __future__ import annotations

import gzip
import hashlib
import json
import threading
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from youtube_learning_system.common import stable_id
from youtube_learning_system.data_manager.live.oauth import (
    OAUTH_CLIENT_TARGET,
    OAuthService,
)
from youtube_learning_system.data_manager.live.provider import ProviderError
from youtube_learning_system.data_manager.live.reporting import (
    GoogleReportingProvider,
    REPORTING_SCOPE,
    ReportDownload,
    ReportValidationError,
    ReportingService,
    _normalize_reporting_calendar_date,
)
from youtube_learning_system.data_manager.live.secret_store import InMemorySecretStore
from youtube_learning_system.data_manager.live.service import LiveAcquisitionService
from youtube_learning_system.data_manager.server import LearningDataManagerServer
from youtube_learning_system.data_manager.service import DataManagerService
from youtube_learning_system.storage import read_json, write_json


NOW = datetime(2026, 7, 26, 12, 0, tzinfo=timezone.utc)
CONNECTION_ID = "oauth_connection:reporting_fixture"
CHANNEL_ID = "UC_REPORTING_OWNER"


class ReportingBackend:
    def __init__(self):
        self.report_types_pages = [
            {
                "reportTypes": [
                    {"id": "channel_basic_a3", "name": "User activity", "systemManaged": False},
                    {"id": "channel_revenue_a1", "name": "Revenue", "systemManaged": False},
                    {"id": "content_owner_basic_a3", "name": "CMS report", "systemManaged": False},
                ],
                "nextPageToken": "types-2",
            },
            {
                "reportTypes": [
                    {"id": "channel_traffic_source_a3", "name": "Traffic sources", "systemManaged": False},
                    {"id": "channel_system_a1", "name": "System managed", "systemManaged": True},
                ]
            },
        ]
        self.jobs: list[dict] = []
        self.reports_pages: list[dict] = [{"reports": []}]
        self.downloads: dict[str, bytes | ReportDownload | Exception] = {}
        self.calls: list[tuple[str, object]] = []
        self.create_count = 0
        self.fail_report_list_once = False

    def provider(self):
        return FakeReportingProvider(self)


class FakeReportingProvider:
    def __init__(self, backend: ReportingBackend):
        self.backend = backend
        self.request_count = 0

    def _record(self, name, value=None):
        self.request_count += 1
        self.backend.calls.append((name, value))

    def list_report_types(self, page_token=None):
        self._record("list_report_types", page_token)
        return self.backend.report_types_pages[1 if page_token else 0]

    def list_jobs(self, page_token=None):
        self._record("list_jobs", page_token)
        return {"jobs": list(self.backend.jobs)}

    def create_job(self, report_type_id):
        self._record("create_job", report_type_id)
        self.backend.create_count += 1
        job = {
            "id": f"remote-job-{self.backend.create_count}",
            "reportTypeId": report_type_id,
            "name": "Official report job",
            "createTime": "2026-07-26T12:00:00Z",
            "systemManaged": False,
        }
        self.backend.jobs.append(job)
        return job

    def list_reports(self, job_id, start_date, end_date, page_token=None):
        self._record("list_reports", {
            "job_id": job_id,
            "start_date": start_date,
            "end_date": end_date,
            "page_token": page_token,
        })
        if self.backend.fail_report_list_once:
            self.backend.fail_report_list_once = False
            raise ProviderError("temporary", 503, retryable=True)
        return self.backend.reports_pages[1 if page_token else 0]

    def download_report(self, download_url):
        self._record("download_report", download_url)
        value = self.backend.downloads[download_url]
        if isinstance(value, Exception):
            self.backend.downloads[download_url] = (
                "date,channel_id,video_id,views,custom_field\r\n"
                f"2026-07-25,{CHANNEL_ID},video-1,0,resumed\r\n"
            ).encode()
            raise value
        if isinstance(value, ReportDownload):
            return value
        return ReportDownload(value, content_type="text/csv; charset=utf-8")


class TinyTargetedProvider:
    request_count = 0

    def channel_details(self, channel_id):
        return {"items": [{
            "id": channel_id,
            "snippet": {"title": "Reporting Owner", "description": ""},
            "contentDetails": {"relatedPlaylists": {"uploads": "uploads-owner"}},
            "statistics": {"videoCount": "1"},
            "status": {"privacyStatus": "public"},
        }]}

    def list_uploads(self, playlist_id, page_token=None):
        return {"items": [{"contentDetails": {"videoId": "targeted-video"}}]}

    def video_details(self, video_ids):
        return {"items": [{
            "id": "targeted-video",
            "snippet": {
                "title": "Targeted video",
                "description": "",
                "publishedAt": "2026-07-25T00:00:00Z",
                "categoryId": "22",
                "thumbnails": {},
            },
            "contentDetails": {"duration": "PT1M"},
            "statistics": {"viewCount": "0"},
            "status": {"privacyStatus": "public"},
        }]}

    def analytics_report(self, params):
        return {
            "columnHeaders": [
                {"name": "day"},
                {"name": "video"},
                {"name": "views"},
                {"name": "likes"},
                {"name": "comments"},
                {"name": "shares"},
                {"name": "subscribersGained"},
                {"name": "subscribersLost"},
                {"name": "estimatedMinutesWatched"},
                {"name": "averageViewDuration"},
                {"name": "averageViewPercentage"},
            ],
            "rows": [["2026-07-25", "targeted-video", 0, 0, 0, 0, 0, 0, 0, 0, 0]],
        }


class FakeOAuthRefreshTransport:
    def __init__(self, error: Exception | None = None):
        self.request_count = 0
        self.error = error

    def refresh(self, _config, _refresh_token):
        self.request_count += 1
        if self.error is not None:
            raise self.error
        return {
            "access_token": "SYNTHETIC_REFRESHED_ACCESS_TOKEN",
            "expires_in": 3600,
        }


class ScriptedRawBody:
    def __init__(self, body: bytes):
        self.body = body

    def read(self, decode_content=False):
        assert decode_content is False
        return self.body


class ScriptedReportingResponse:
    def __init__(self, status_code: int, body: bytes = b""):
        self.status_code = status_code
        self.raw = ScriptedRawBody(body)
        self.headers = {"Content-Type": "text/csv; charset=utf-8"}
        self.closed = False

    def close(self):
        self.closed = True


class ScriptedReportingSession:
    def __init__(self, responses: list[ScriptedReportingResponse]):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        if not self.responses:
            raise AssertionError("unexpected protected HTTP attempt")
        return self.responses.pop(0)


def setup_reporting(
    tmp_path: Path,
    scopes: list[str] | None = None,
    rejection_diagnostic_limit: int = 1024 * 1024,
):
    root = tmp_path / "runtime"
    manager = DataManagerService(root, now=lambda: NOW)
    record = manager.register_channel("Reporting Owner", CHANNEL_ID, "US", "en")
    studio_channel_id = record["channel"]["studio_channel_id"]
    oauth = OAuthService(
        root,
        store=InMemorySecretStore(),
        now=lambda: NOW,
        browser_open=lambda _url: False,
    )
    token_ref = "fixture-token-reference"
    oauth.store.set_json(token_ref, {"access_token": "SYNTHETIC_ACCESS_TOKEN"})
    write_json(oauth.connections_path, {
        "schema_name": "owned_live_connections",
        "schema_version": "1.0.0",
        "connections": [{
            "connection_id": CONNECTION_ID,
            "connection_type": "OWNED_AUTHORIZED",
            "authorization_classification": "READ_ONLY_AUTHORIZED",
            "credential_reference": token_ref,
            "granted_scopes": scopes or [
                "https://www.googleapis.com/auth/youtube.readonly",
                REPORTING_SCOPE,
            ],
            "status": "ACTIVE",
            "created_at": "2026-07-26T12:00:00Z",
            "connected_at": "2026-07-26T12:00:00Z",
            "last_validated_at": "2026-07-26T12:00:00Z",
            "revoked_at": None,
            "account_display_name": None,
            "discovered_channels": [CHANNEL_ID],
        }],
    })
    registry = manager._registry()
    channel_record = registry["channels"][0]
    live_connection_id = stable_id("authorized_connection", CONNECTION_ID, CHANNEL_ID)
    channel_record["live_connection_id"] = live_connection_id
    channel_record["live_connection"] = manager.contracts.validate("data_connection_reference", {
        "schema_name": "data_connection_reference",
        "schema_version": "0.1.0-draft",
        "connection_id": live_connection_id,
        "connection_type": "OWNED_AUTHORIZED",
        "studio_channel_ids": [studio_channel_id],
        "authorized_account_scope": CONNECTION_ID,
        "authorization_classification": "READ_ONLY_AUTHORIZED",
        "status": "ACTIVE",
        "created_at": "2026-07-26T12:00:00Z",
        "validated_at": "2026-07-26T12:00:00Z",
        "revoked_at": None,
    })
    write_json(manager.registry_path, registry)
    backend = ReportingBackend()
    service = ReportingService(
        manager,
        oauth,
        lambda _connection_id: backend.provider(),
        now=lambda: NOW,
        sleep=lambda _seconds: None,
        rejection_diagnostic_limit=rejection_diagnostic_limit,
    )
    return manager, oauth, backend, service, studio_channel_id


def create_job(service: ReportingService, studio_channel_id: str):
    discovered = service.discover_report_types(CONNECTION_ID)
    assert [item["report_type_id"] for item in discovered["report_types"]] == [
        "channel_traffic_source_a3",
        "channel_basic_a3",
    ]
    return service.create_or_reuse_job(
        CONNECTION_ID,
        studio_channel_id,
        "channel_basic_a3",
        "2026-07-01",
        "2026-07-25",
    )


def report(report_id: str, page: str = "") -> dict:
    start = "2026-07-24" if "two" in report_id else "2026-07-25"
    end = "2026-07-25" if "two" in report_id else "2026-07-26"
    return {
        "id": report_id,
        "createTime": "2026-07-26T12:00:00Z",
        "startTime": f"{start}T00:00:00Z",
        "endTime": f"{end}T00:00:00Z",
        "downloadUrl": f"https://youtubereporting.googleapis.com/v1/media/{report_id}{page}",
    }


def valid_csv(
    label: str = "quoted, \"Unicode Việt\"",
    observed_date: str = "2026-07-25",
) -> bytes:
    escaped = label.replace('"', '""')
    return (
        "date,channel_id,video_id,views,custom_field\r\n"
        f"{observed_date},{CHANNEL_ID},video-1,0,\"{escaped}\"\r\n"
    ).encode("utf-8")


def setup_scripted_download(
    tmp_path: Path,
    responses: list[ScriptedReportingResponse],
    *,
    expired_token: bool = False,
    refresh_error: Exception | None = None,
    reports: list[dict] | None = None,
):
    manager, oauth, backend, fixture_service, studio_channel_id = setup_reporting(
        tmp_path
    )
    created = create_job(fixture_service, studio_channel_id)
    backend.reports_pages = [{"reports": reports or [report("report-one")]}]
    fixture_service.refresh_availability(created["reporting_job_id"])

    transport = FakeOAuthRefreshTransport(refresh_error)
    oauth.transport = transport
    oauth.store.set_json(OAUTH_CLIENT_TARGET, {
        "client_id": "synthetic.apps.googleusercontent.com",
        "client_secret": "SYNTHETIC_CLIENT_SECRET",
    })
    token_reference = oauth.connection(CONNECTION_ID)["credential_reference"]
    expires_at = (
        NOW - timedelta(seconds=1)
        if expired_token
        else NOW + timedelta(hours=1)
    )
    oauth.store.set_json(token_reference, {
        "access_token": "SYNTHETIC_ACCESS_TOKEN",
        "refresh_token": "SYNTHETIC_REFRESH_TOKEN",
        "expires_at": expires_at.isoformat().replace("+00:00", "Z"),
    })

    state_path = fixture_service._state_path(created["reporting_job_id"])
    state = read_json(state_path)
    for name in (
        "request_count",
        "retry_count",
        "oauth_request_count",
        "logical_download_operations",
        "protected_http_attempts",
        "token_refresh_requests",
        "auth_refresh_replays",
        "provider_retries",
        "validation_rejections",
        "validation_rejection_count",
    ):
        state[name] = 0
    state["counter_history_complete"] = True
    write_json(state_path, state)

    session = ScriptedReportingSession(responses)
    service = ReportingService(
        manager,
        oauth,
        lambda connection_id: GoogleReportingProvider(
            oauth,
            connection_id,
            session=session,
        ),
        now=lambda: NOW,
        sleep=lambda _seconds: None,
    )
    return manager, oauth, service, session, transport, created["reporting_job_id"]


def setup_offline_replay(tmp_path: Path):
    manager, _, backend, service, studio_channel_id = setup_reporting(tmp_path)
    created = create_job(service, studio_channel_id)
    item = report("offline-replay-report")
    backend.reports_pages = [{"reports": [item]}]
    service.refresh_availability(created["reporting_job_id"])

    decoded = valid_csv(
        "offline-replay",
        observed_date="20260725",
    )
    exact = gzip.compress(decoded)
    state_path = service._state_path(created["reporting_job_id"])
    state = read_json(state_path)
    selected = state["reports"][0]
    selected["validation_rejection_count"] = 1
    selected["status"] = "DOWNLOAD_REJECTED_VALIDATION"
    selected["failure_summary"] = "The CSV contains an invalid reporting date."
    selected["failure_reason_code"] = "INVALID_DATE_VALUE"
    selected["retry_available"] = True
    state["status"] = "PARTIAL"
    state["validation_rejection_count"] = 1
    state["validation_rejections"] = 1
    rejection = service._preserve_rejected_report(
        state,
        selected,
        ReportDownload(
            exact,
            content_type="text/csv",
            content_encoding="gzip",
        ),
    )
    selected["checksum"] = rejection["response_sha256"]
    selected["rejection_recorded"] = True
    selected["latest_rejection"] = service._public_rejection(rejection)
    selected["rejection_ids"] = [rejection["rejection_id"]]
    write_json(state_path, state)
    return (
        manager,
        backend,
        service,
        created["reporting_job_id"],
        item["id"],
        rejection,
        state_path,
        exact,
        decoded,
    )


@pytest.mark.parametrize(
    ("official_value", "normalized"),
    [
        ("20260725", "2026-07-25"),
        ("2026-07-25", "2026-07-25"),
    ],
)
def test_reporting_calendar_date_accepts_only_supported_official_formats(
    official_value: str,
    normalized: str,
) -> None:
    assert _normalize_reporting_calendar_date(official_value) == normalized


@pytest.mark.parametrize(
    "official_value",
    [
        "20261301",
        "20260230",
        "2026725",
        "202607250",
        "2026O725",
        "07/25/2026",
        "2026-7-25",
        " 20260725",
        "20260725 ",
        "20260725Z",
        "+20260725",
        "20260725.0",
    ],
)
def test_reporting_calendar_date_rejects_invalid_or_ambiguous_values(
    official_value: str,
) -> None:
    with pytest.raises(ReportValidationError) as raised:
        _normalize_reporting_calendar_date(official_value)
    assert raised.value.code == "INVALID_DATE_VALUE"


def test_compact_row_dates_are_normalized_for_coverage_without_raw_rewrite(
    tmp_path: Path,
) -> None:
    manager, _, backend, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    item = report("compact-range-report")
    item["startTime"] = "2026-07-24T07:00:00Z"
    item["endTime"] = "2026-07-26T07:00:00Z"
    payload = (
        "date,channel_id,video_id,views\r\n"
        f"20260724,{CHANNEL_ID},video-1,0\r\n"
        f"20260725,{CHANNEL_ID},video-2,0\r\n"
    ).encode()
    backend.reports_pages = [{"reports": [item]}]
    backend.downloads[item["downloadUrl"]] = payload
    service.refresh_availability(job["reporting_job_id"])

    result = service.download_available(job["reporting_job_id"])
    detail = manager.dataset_detail(result["dataset_ids"][0])
    dataset_root = (
        manager.root
        / "datasets"
        / result["dataset_ids"][0].replace(":", "_")
    )

    assert detail["manifest"]["row_count"] == 2
    assert detail["manifest"]["data_date_range"] == {
        "start_date": "2026-07-24",
        "end_date": "2026-07-25",
    }
    assert detail["source_descriptor"]["official_start_date"] == "2026-07-24"
    assert detail["source_descriptor"]["official_end_date"] == "2026-07-25"
    assert (dataset_root / "raw" / "official_report.csv").read_bytes() == payload


def test_reporting_row_date_uses_inclusive_start_and_exclusive_end(
    tmp_path: Path,
) -> None:
    manager, _, backend, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    item = report("outside-period-report")
    backend.reports_pages = [{"reports": [item]}]
    backend.downloads[item["downloadUrl"]] = valid_csv(
        "exclusive-end",
        observed_date="20260726",
    )
    service.refresh_availability(job["reporting_job_id"])

    result = service.download_available(job["reporting_job_id"])

    assert result["reports"][0]["failure_reason_code"] == "DATE_IDENTITY_MISMATCH"
    assert result["reports_downloaded"] == 0
    assert manager.list_datasets() == []


def test_invalid_report_timestamp_is_distinct_from_invalid_row_date(
    tmp_path: Path,
) -> None:
    manager, _, backend, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    item = report("invalid-period-report")
    item["startTime"] = "20260725"
    backend.reports_pages = [{"reports": [item]}]
    backend.downloads[item["downloadUrl"]] = valid_csv(
        "valid-row",
        observed_date="20260725",
    )
    service.refresh_availability(job["reporting_job_id"])

    result = service.download_available(job["reporting_job_id"])

    assert result["reports"][0]["failure_reason_code"] == "INVALID_REPORT_PERIOD"
    assert result["reports_downloaded"] == 0
    assert manager.list_datasets() == []


def test_empty_valid_reporting_csv_uses_metadata_calendar_coverage(
    tmp_path: Path,
) -> None:
    manager, _, backend, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    item = report("empty-report")
    backend.reports_pages = [{"reports": [item]}]
    backend.downloads[item["downloadUrl"]] = b"date,channel_id,video_id,views\r\n"
    service.refresh_availability(job["reporting_job_id"])

    result = service.download_available(job["reporting_job_id"])
    detail = manager.dataset_detail(result["dataset_ids"][0])

    assert detail["manifest"]["row_count"] == 0
    assert detail["manifest"]["completeness_status"] == "EMPTY"
    assert detail["manifest"]["data_date_range"] == {
        "start_date": "2026-07-25",
        "end_date": "2026-07-25",
    }


def test_offline_quarantine_replay_is_network_free_atomic_and_idempotent(
    tmp_path: Path,
) -> None:
    (
        manager,
        backend,
        service,
        job_id,
        report_id,
        rejection,
        state_path,
        exact,
        decoded,
    ) = setup_offline_replay(tmp_path)
    rejection_dir = next(
        manager.root.glob(
            "reporting_rejections/**/"
            + rejection["rejection_id"].replace(":", "_")
        )
    )
    rejection_before = {
        path.name: path.read_bytes()
        for path in rejection_dir.iterdir()
        if path.is_file()
    }
    calls_before = list(backend.calls)

    first = service.replay_quarantined_response(
        job_id,
        report_id,
        rejection["rejection_id"],
    )
    dataset_id = first["offline_replay"]["dataset_id"]
    dataset_root = manager.root / "datasets" / dataset_id.replace(":", "_")
    dataset_before = {
        path.relative_to(dataset_root): path.read_bytes()
        for path in dataset_root.rglob("*")
        if path.is_file()
    }
    state_before_retry = state_path.read_bytes()
    retry = service.replay_quarantined_response(
        job_id,
        report_id,
        rejection["rejection_id"],
    )
    dataset_after = {
        path.relative_to(dataset_root): path.read_bytes()
        for path in dataset_root.rglob("*")
        if path.is_file()
    }
    rejection_after = {
        path.name: path.read_bytes()
        for path in rejection_dir.iterdir()
        if path.is_file()
    }
    detail = manager.dataset_detail(dataset_id)
    execution = read_json(dataset_root / "reporting_execution.json")

    assert first["offline_replay"]["status"] == "PUBLISHED"
    assert retry["offline_replay"]["status"] == "IDEMPOTENT"
    assert first["reports_downloaded"] == 1
    assert first["reports"][0]["latest_rejection"]["rejection_id"] == rejection["rejection_id"]
    assert first["reports"][0]["retry_available"] is False
    assert retry["dataset_ids"] == [dataset_id]
    assert state_path.read_bytes() == state_before_retry
    assert dataset_before == dataset_after
    assert rejection_before == rejection_after
    assert backend.calls == calls_before
    assert detail["manifest"]["row_count"] == 1
    assert detail["manifest"]["content_sha256"] == hashlib.sha256(exact).hexdigest()
    assert detail["source_descriptor"]["byte_size"] == len(exact)
    assert detail["source_descriptor"]["logical_row_count"] == 1
    assert detail["source_descriptor"]["official_start_date"] == "2026-07-25"
    assert detail["source_descriptor"]["official_end_date"] == "2026-07-25"
    assert (dataset_root / "raw" / "official_response.bin").read_bytes() == exact
    assert (dataset_root / "raw" / "official_report.csv").read_bytes() == decoded
    assert execution["logical_download_operations"] == 0
    assert execution["protected_http_attempts"] == 0
    assert execution["offline_quarantine_replay"] is True


def test_offline_replay_dataset_exports_with_valid_rows_and_checksums(
    tmp_path: Path,
) -> None:
    (
        manager,
        _,
        service,
        job_id,
        report_id,
        rejection,
        _,
        _,
        _,
    ) = setup_offline_replay(tmp_path)
    replay = service.replay_quarantined_response(
        job_id,
        report_id,
        rejection["rejection_id"],
    )

    exported = manager.create_export([replay["offline_replay"]["dataset_id"]])
    with zipfile.ZipFile(exported["zip_path"]) as archive:
        names = archive.namelist()
        checksum_lines = archive.read("checksums.sha256").decode().splitlines()
        checksums = {
            name: digest
            for digest, name in (line.split("  ", 1) for line in checksum_lines)
        }
        for name, expected in checksums.items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == expected
        manifest = json.loads(archive.read("manifest.json"))
        bulk_name = next(
            name for name in names if name.startswith("bulk_reports/")
        )
        descriptor = next(
            item for item in manifest["files"] if item["storage_location"] == bulk_name
        )
        assert len(names) == len(set(names))
        assert descriptor["row_count"] == 1
        assert manifest["no_secrets"] is True


def test_google_adapter_preserves_exact_wire_bytes_and_safe_transport_metadata() -> None:
    exact_bytes = gzip.compress(valid_csv("wire-bytes"))

    class RawBody:
        def __init__(self):
            self.decode_content_values: list[bool] = []

        def read(self, decode_content=False):
            self.decode_content_values.append(decode_content)
            return exact_bytes

    class Response:
        status_code = 200
        headers = {
            "Content-Type": "application/octet-stream",
            "Content-Encoding": "gzip",
        }

        def __init__(self):
            self.raw = RawBody()
            self.closed = False

        def close(self):
            self.closed = True

    class Session:
        def __init__(self):
            self.response = Response()
            self.calls: list[dict] = []

        def request(self, method, url, **kwargs):
            self.calls.append({"method": method, "url": url, **kwargs})
            return self.response

    class OAuth:
        class Transport:
            request_count = 0

        transport = Transport()

        @staticmethod
        def access_token(_connection_id):
            return "SYNTHETIC_ACCESS_TOKEN"

        @staticmethod
        def refresh_access_token(_connection_id):
            raise AssertionError("refresh must not occur")

    session = Session()
    provider = GoogleReportingProvider(OAuth(), CONNECTION_ID, session=session)
    result = provider.download_report(
        "https://youtubereporting.googleapis.com/v1/media/report-one"
    )

    assert result.exact_response_bytes == exact_bytes
    assert result.content_type == "application/octet-stream"
    assert result.content_encoding == "gzip"
    assert session.calls[0]["stream"] is True
    assert session.response.raw.decode_content_values == [False]
    assert session.response.closed is True
    assert provider.request_count == 1


def test_reporting_download_with_fresh_token_uses_one_protected_attempt(
    tmp_path: Path,
) -> None:
    manager, _, service, session, transport, job_id = setup_scripted_download(
        tmp_path,
        [ScriptedReportingResponse(200, valid_csv("fresh-token"))],
    )

    result = service.download_available(job_id, max_reports=1, request_budget=1)

    assert result["logical_download_operations"] == 1
    assert result["protected_http_attempts"] == 1
    assert result["token_refresh_requests"] == 0
    assert result["auth_refresh_replays"] == 0
    assert result["provider_retries"] == 0
    assert result["reports_downloaded"] == 1
    assert len(session.calls) == 1
    assert transport.request_count == 0
    dataset_id = result["dataset_ids"][0]
    execution = read_json(
        manager.root
        / "datasets"
        / dataset_id.replace(":", "_")
        / "reporting_execution.json"
    )
    assert execution["protected_http_attempts"] == 1
    assert execution["token_refresh_requests"] == 0


def test_reporting_download_proactively_refreshes_reliably_expired_token(
    tmp_path: Path,
) -> None:
    _, _, service, session, transport, job_id = setup_scripted_download(
        tmp_path,
        [ScriptedReportingResponse(200, valid_csv("proactive-refresh"))],
        expired_token=True,
    )

    result = service.download_available(job_id, max_reports=1, request_budget=1)

    assert result["logical_download_operations"] == 1
    assert result["protected_http_attempts"] == 1
    assert result["token_refresh_requests"] == 1
    assert result["auth_refresh_replays"] == 0
    assert len(session.calls) == 1
    assert transport.request_count == 1


def test_reporting_401_refresh_replay_stays_in_one_logical_budget_and_publishes_once(
    tmp_path: Path,
) -> None:
    manager, _, service, session, transport, job_id = setup_scripted_download(
        tmp_path,
        [
            ScriptedReportingResponse(401),
            ScriptedReportingResponse(200, valid_csv("auth-replay")),
        ],
    )

    result = service.download_available(job_id, max_reports=1, request_budget=1)

    assert result["logical_download_operations"] == 1
    assert result["protected_http_attempts"] == 2
    assert result["token_refresh_requests"] == 1
    assert result["auth_refresh_replays"] == 1
    assert result["provider_retries"] == 0
    assert result["validation_rejections"] == 0
    assert result["reports_downloaded"] == 1
    assert len(result["dataset_ids"]) == 1
    assert len(session.calls) == 2
    assert transport.request_count == 1
    first, replay = session.calls
    for field in ("method", "url", "params", "json", "stream"):
        assert replay[field] == first[field]
    assert first["headers"] != replay["headers"]

    dataset_id = result["dataset_ids"][0]
    dataset_root = manager.root / "datasets" / dataset_id.replace(":", "_")
    execution = read_json(dataset_root / "reporting_execution.json")
    assert execution["logical_download_operations"] == 1
    assert execution["protected_http_attempts"] == 2
    assert execution["token_refresh_requests"] == 1
    assert execution["auth_refresh_replays"] == 1
    before = {
        path.relative_to(dataset_root): path.read_bytes()
        for path in dataset_root.rglob("*")
        if path.is_file()
    }

    repeated = service.download_available(job_id, max_reports=1, request_budget=1)
    after = {
        path.relative_to(dataset_root): path.read_bytes()
        for path in dataset_root.rglob("*")
        if path.is_file()
    }
    assert repeated["dataset_ids"] == result["dataset_ids"]
    assert before == after
    assert len(session.calls) == 2

    serialized = b"\n".join(
        path.read_bytes() for path in manager.root.rglob("*") if path.is_file()
    )
    for secret in (
        b"SYNTHETIC_ACCESS_TOKEN",
        b"SYNTHETIC_REFRESHED_ACCESS_TOKEN",
        b"SYNTHETIC_REFRESH_TOKEN",
        b"SYNTHETIC_CLIENT_SECRET",
        b"Authorization",
    ):
        assert secret not in serialized


def test_reporting_401_replay_401_stops_without_dataset_or_second_refresh(
    tmp_path: Path,
) -> None:
    manager, _, service, session, transport, job_id = setup_scripted_download(
        tmp_path,
        [ScriptedReportingResponse(401), ScriptedReportingResponse(401)],
    )

    result = service.download_available(job_id, max_reports=1, request_budget=1)

    assert result["status"] == "PARTIAL"
    assert result["resumable"] is True
    assert result["logical_download_operations"] == 1
    assert result["protected_http_attempts"] == 2
    assert result["token_refresh_requests"] == 1
    assert result["auth_refresh_replays"] == 1
    assert result["reports_downloaded"] == 0
    assert result["reports"][0]["failure_reason_code"] == "AUTH_REPLAY_UNAUTHORIZED"
    assert not any((manager.root / "reporting_rejections").glob("*"))
    assert len(session.calls) == 2
    assert transport.request_count == 1


def test_reporting_refresh_failure_stops_before_replay_with_safe_failure(
    tmp_path: Path,
) -> None:
    _, _, service, session, transport, job_id = setup_scripted_download(
        tmp_path,
        [ScriptedReportingResponse(401)],
        refresh_error=ValueError("SYNTHETIC_REFRESH_TOKEN leaked detail"),
    )

    result = service.download_available(job_id, max_reports=1, request_budget=1)

    assert result["status"] == "PARTIAL"
    assert result["protected_http_attempts"] == 1
    assert result["token_refresh_requests"] == 1
    assert result["auth_refresh_replays"] == 0
    assert result["reports_downloaded"] == 0
    assert result["reports"][0]["failure_reason_code"] == "AUTH_REFRESH_FAILED"
    assert "SYNTHETIC" not in json.dumps(result)
    assert len(session.calls) == 1
    assert transport.request_count == 1


def test_reporting_budget_one_never_selects_a_second_report(
    tmp_path: Path,
) -> None:
    _, _, service, session, transport, job_id = setup_scripted_download(
        tmp_path,
        [
            ScriptedReportingResponse(401),
            ScriptedReportingResponse(200, valid_csv("first-only")),
        ],
        reports=[report("report-one"), report("report-two")],
    )

    result = service.download_available(job_id, max_reports=2, request_budget=1)

    assert result["logical_download_operations"] == 1
    assert result["protected_http_attempts"] == 2
    assert result["token_refresh_requests"] == 1
    assert result["auth_refresh_replays"] == 1
    assert result["reports_downloaded"] == 1
    assert [item["status"] for item in result["reports"]].count("AVAILABLE") == 1
    assert len(session.calls) == 2
    assert transport.request_count == 1


def test_non_auth_provider_retry_remains_bounded_inside_one_logical_download(
    tmp_path: Path,
) -> None:
    manager, _, backend, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    item = report("retryable-download")
    backend.reports_pages = [{"reports": [item]}]
    backend.downloads[item["downloadUrl"]] = ProviderError(
        "temporary",
        503,
        retryable=True,
    )
    service.refresh_availability(job["reporting_job_id"])

    result = service.download_available(
        job["reporting_job_id"],
        max_reports=1,
        request_budget=2,
    )

    assert result["reports_downloaded"] == 1
    assert result["logical_download_operations"] == 1
    assert result["provider_retries"] == 1
    assert result["auth_refresh_replays"] == 0
    download_calls = [
        call for call in backend.calls if call[0] == "download_report"
    ]
    assert len(download_calls) == 2
    execution = read_json(
        manager.root
        / "datasets"
        / result["dataset_ids"][0].replace(":", "_")
        / "reporting_execution.json"
    )
    assert execution["protected_http_attempts"] == 2
    assert execution["provider_retries"] == 1


def test_historical_reporting_state_does_not_fabricate_separate_counters(
    tmp_path: Path,
) -> None:
    _, _, _, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    state_path = service._state_path(job["reporting_job_id"])
    state = read_json(state_path)
    for name in (
        "logical_download_operations",
        "protected_http_attempts",
        "token_refresh_requests",
        "auth_refresh_replays",
        "provider_retries",
        "validation_rejections",
        "counter_history_complete",
    ):
        state.pop(name, None)
    state["request_count"] = 4
    state["oauth_request_count"] = 1
    write_json(state_path, state)
    before = state_path.read_bytes()

    result = service.list_jobs()[0]

    assert result["request_count"] == 4
    assert result["oauth_request_count"] == 1
    assert result["protected_http_attempts"] == 0
    assert result["token_refresh_requests"] == 0
    assert result["counter_history_complete"] is False
    assert state_path.read_bytes() == before


def test_reporting_validation_rejection_after_auth_replay_uses_quarantine(
    tmp_path: Path,
) -> None:
    manager, _, service, session, transport, job_id = setup_scripted_download(
        tmp_path,
        [
            ScriptedReportingResponse(401),
            ScriptedReportingResponse(
                200,
                b"date,channel_id,views\r\n2026-07-25,WRONG_CHANNEL,1\r\n",
            ),
        ],
    )

    result = service.download_available(job_id, max_reports=1, request_budget=1)

    assert result["reports_downloaded"] == 0
    assert result["protected_http_attempts"] == 2
    assert result["token_refresh_requests"] == 1
    assert result["auth_refresh_replays"] == 1
    assert result["validation_rejections"] == 1
    assert result["reports"][0]["status"] == "DOWNLOAD_REJECTED_VALIDATION"
    assert result["reports"][0]["rejection_recorded"] is True
    assert not any((manager.root / "datasets").glob("*"))
    assert len(list((manager.root / "reporting_rejections").glob("*/*"))) == 1
    assert len(session.calls) == 2
    assert transport.request_count == 1


def test_discovery_filters_monetary_cms_and_system_managed_types(tmp_path: Path) -> None:
    _, _, backend, service, _ = setup_reporting(tmp_path)
    result = service.discover_report_types(CONNECTION_ID)
    assert result["scope_compatible"] is True
    assert result["required_scope"] == REPORTING_SCOPE
    assert len(result["report_types"]) == 2
    assert result["request_count"] == 2
    assert not any(
        marker in json.dumps(result).casefold()
        for marker in ("revenue", "content_owner", "system managed")
    )
    assert len([call for call in backend.calls if call[0] == "list_report_types"]) == 2


def test_reporting_scope_gate_does_not_start_consent_or_provider(tmp_path: Path) -> None:
    _, _, backend, service, _ = setup_reporting(
        tmp_path,
        scopes=["https://www.googleapis.com/auth/youtube.readonly"],
    )
    with pytest.raises(ValueError, match=REPORTING_SCOPE):
        service.discover_report_types(CONNECTION_ID)
    assert backend.calls == []


def test_existing_remote_job_is_reused_and_duplicate_creation_is_prevented(tmp_path: Path) -> None:
    _, _, backend, service, studio_channel_id = setup_reporting(tmp_path)
    backend.jobs.append({
        "id": "existing-remote-job",
        "reportTypeId": "channel_basic_a3",
        "name": "Existing",
        "createTime": "2026-07-20T00:00:00Z",
        "systemManaged": False,
    })
    first = create_job(service, studio_channel_id)
    retry = service.create_or_reuse_job(
        CONNECTION_ID,
        studio_channel_id,
        "channel_basic_a3",
        "2026-07-01",
        "2026-07-25",
    )
    assert first["remote_job_id"] == "existing-remote-job"
    assert first["remote_job_reused"] is True
    assert retry["reporting_job_id"] == first["reporting_job_id"]
    assert backend.create_count == 0


def test_job_without_report_remains_waiting_and_creates_no_dataset(tmp_path: Path) -> None:
    manager, _, _, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    refreshed = service.refresh_availability(job["reporting_job_id"])
    assert refreshed["status"] == "WAITING_FOR_REPORT"
    assert refreshed["next_action"] == "REFRESH_AVAILABILITY"
    assert refreshed["reports_available"] == 0
    assert manager.list_datasets() == []
    history = manager.list_collection_jobs()
    assert history[0]["collection_type"] == "REPORTING_API"
    assert history[0]["result_dataset"]["dataset_id"] is None


def test_newest_backfill_report_wins_for_same_official_period(tmp_path: Path) -> None:
    _, _, backend, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    old = report("backfill-old")
    new = report("backfill-new")
    old["createTime"] = "2026-07-25T01:00:00Z"
    new["createTime"] = "2026-07-26T01:00:00Z"
    backend.reports_pages = [{"reports": [old, new]}]
    refreshed = service.refresh_availability(job["reporting_job_id"])
    assert refreshed["reports_available"] == 1
    assert refreshed["reports"][0]["remote_report_id"] == "backfill-new"
    assert refreshed["duplicate_reports_skipped"] == 1


def test_polling_retry_is_bounded_and_can_be_stopped_without_remote_delete(
    tmp_path: Path,
) -> None:
    _, _, backend, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    backend.fail_report_list_once = True
    refreshed = service.refresh_availability(job["reporting_job_id"], request_budget=2)
    assert refreshed["status"] == "WAITING_FOR_REPORT"
    assert refreshed["retry_count"] == 1
    report_calls = [call for call in backend.calls if call[0] == "list_reports"]
    assert len(report_calls) == 2
    stopped = service.stop_polling(job["reporting_job_id"])
    assert stopped["polling_stopped"] is True
    assert stopped["remote_job_id"] == job["remote_job_id"]
    assert not any(call[0] == "delete_job" for call in backend.calls)


def test_paginated_report_download_creates_valid_immutable_dataset(tmp_path: Path) -> None:
    manager, _, backend, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    one = report("report-one")
    two = report("report-two")
    backend.reports_pages = [
        {"reports": [one], "nextPageToken": "reports-2"},
        {"reports": [two]},
    ]
    backend.downloads[one["downloadUrl"]] = valid_csv()
    backend.downloads[two["downloadUrl"]] = valid_csv(
        "second",
        observed_date="2026-07-24",
    )
    refreshed = service.refresh_availability(job["reporting_job_id"])
    assert refreshed["status"] == "REPORT_AVAILABLE"
    assert refreshed["reports_available"] == 2
    downloaded = service.download_available(job["reporting_job_id"], max_reports=1)
    assert downloaded["status"] == "PARTIAL"
    assert downloaded["resumable"] is True
    dataset_id = downloaded["dataset_ids"][0]
    detail = manager.dataset_detail(dataset_id)
    assert detail["manifest"]["record_schema_id"] == "youtube_reporting_raw_bulk/1.0.0"
    assert detail["manifest"]["row_count"] == 1
    assert detail["manifest"]["parent_dataset_id"] is None
    assert detail["source_descriptor"]["source_api"] == "YOUTUBE_REPORTING_API"
    assert detail["source_descriptor"]["logical_row_count"] == 1
    source = manager.root / "datasets" / dataset_id.replace(":", "_") / "raw" / "official_report.csv"
    assert source.read_bytes() == valid_csv()
    assert detail["manifest"]["content_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()


def test_incremental_parent_lineage_and_duplicate_report_idempotency(tmp_path: Path) -> None:
    manager, _, backend, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    reports = [report("report-one"), report("report-two")]
    backend.reports_pages = [{"reports": reports}]
    for item in reports:
        backend.downloads[item["downloadUrl"]] = valid_csv(
            item["id"],
            observed_date=(
                "2026-07-24"
                if item["id"] == "report-two"
                else "2026-07-25"
            ),
        )
    service.refresh_availability(job["reporting_job_id"])
    first = service.download_available(job["reporting_job_id"], max_reports=1)
    second = service.download_available(job["reporting_job_id"], max_reports=1)
    assert second["status"] == "COMPLETE"
    assert len(second["dataset_ids"]) == 2
    first_id, second_id = second["dataset_ids"]
    assert manager.dataset_detail(second_id)["manifest"]["parent_dataset_id"] == first_id
    retry = service.download_available(job["reporting_job_id"], max_reports=1)
    assert retry["dataset_ids"] == second["dataset_ids"]
    assert len(manager.list_datasets()) == 2
    assert first["dataset_ids"][0] == first_id


def test_legacy_official_day_and_channel_headers_are_validated_without_rewrite(
    tmp_path: Path,
) -> None:
    manager, _, backend, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    item = report("legacy-header-report")
    payload = (
        "day,channel,video,views,new_metric\r\n"
        f"2026-07-25,{CHANNEL_ID},video-1,0,preserved\r\n"
    ).encode()
    backend.reports_pages = [{"reports": [item]}]
    backend.downloads[item["downloadUrl"]] = payload
    service.refresh_availability(job["reporting_job_id"])
    result = service.download_available(job["reporting_job_id"])
    detail = manager.dataset_detail(result["dataset_ids"][0])
    assert detail["source_descriptor"]["date_field"] == "day"
    assert detail["source_descriptor"]["channel_identity_field"] == "channel"
    raw = (
        manager.root
        / "datasets"
        / result["dataset_ids"][0].replace(":", "_")
        / "raw"
        / "official_report.csv"
    )
    assert raw.read_bytes() == payload


@pytest.mark.parametrize("payload", [
    b'date,channel_id\n"2026-07-25,UC_REPORTING_OWNER\n',
    b"date,channel_id\n2026-07-25,UC_WRONG\n",
    b"channel_id,views\nUC_REPORTING_OWNER,1\n",
])
def test_malformed_or_mismatched_bulk_csv_is_rejected_safely(
    tmp_path: Path,
    payload: bytes,
) -> None:
    manager, _, backend, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    item = report("bad-report")
    backend.reports_pages = [{"reports": [item]}]
    backend.downloads[item["downloadUrl"]] = payload
    service.refresh_availability(job["reporting_job_id"])
    result = service.download_available(job["reporting_job_id"])
    assert result["status"] == "PARTIAL"
    assert result["malformed_reports_rejected"] == 1
    assert manager.list_datasets() == []
    assert not list((manager.root / "datasets").glob("reporting_dataset_*"))
    rejection_records = list(manager.root.glob("reporting_rejections/**/rejection.json"))
    assert len(rejection_records) == 1
    rejection = read_json(rejection_records[0])
    assert rejection["response_sha256"] == hashlib.sha256(payload).hexdigest()
    assert (rejection_records[0].parent / "official_response.bin").read_bytes() == payload


def test_validation_rejection_preserves_exact_bounded_evidence_and_remains_retryable(
    tmp_path: Path,
) -> None:
    manager, _, backend, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    item = report("signed-url-report")
    item["downloadUrl"] += "?signature=DO_NOT_PRESERVE&token=SECRET_QUERY"
    payload = b"date,channel_id\n2026-07-25,UC_WRONG\n"
    backend.reports_pages = [{"reports": [item]}]
    backend.downloads[item["downloadUrl"]] = ReportDownload(
        payload,
        content_type="text/csv; charset=utf-8",
        content_encoding="identity",
    )

    service.refresh_availability(job["reporting_job_id"])
    first = service.download_available(job["reporting_job_id"])
    second = service.download_available(job["reporting_job_id"])

    assert first["status"] == second["status"] == "PARTIAL"
    assert second["validation_rejection_count"] == 2
    assert second["retry_count"] == 0
    rejected = second["reports"][0]
    assert rejected["status"] == "DOWNLOAD_REJECTED_VALIDATION"
    assert rejected["retry_available"] is True
    assert rejected["validation_rejection_count"] == 2
    assert rejected["latest_rejection"]["failure_code"] == "CHANNEL_IDENTITY_MISMATCH"
    assert rejected["latest_rejection"]["response_byte_size"] == len(payload)
    assert rejected["latest_rejection"]["response_sha256"] == hashlib.sha256(payload).hexdigest()
    assert rejected["latest_rejection"]["retryable"] is True
    assert manager.list_datasets() == []

    records = list(manager.root.glob("reporting_rejections/**/rejection.json"))
    assert len(records) == 2
    assert sorted(read_json(path)["attempt_number"] for path in records) == [1, 2]
    for path in records:
        record = read_json(path)
        assert (path.parent / "official_response.bin").read_bytes() == payload
        assert record["response_byte_size"] == len(payload)
        assert record["response_sha256"] == hashlib.sha256(payload).hexdigest()
        assert record["safe_content_type"] == "text/csv"
        assert record["content_encoding_classification"] == "IDENTITY"
        serialized = json.dumps(record)
        assert "DO_NOT_PRESERVE" not in serialized
        assert "SECRET_QUERY" not in serialized
        assert "Authorization" not in serialized
        assert "SYNTHETIC_ACCESS_TOKEN" not in serialized


def test_rejection_quarantine_limit_records_full_hash_and_truncation(
    tmp_path: Path,
) -> None:
    manager, _, backend, service, studio_channel_id = setup_reporting(
        tmp_path,
        rejection_diagnostic_limit=12,
    )
    job = create_job(service, studio_channel_id)
    item = report("bounded-rejection")
    payload = b"date,channel_id\n2026-07-25,UC_WRONG\n"
    backend.reports_pages = [{"reports": [item]}]
    backend.downloads[item["downloadUrl"]] = ReportDownload(
        payload,
        content_type="text/csv",
    )

    service.refresh_availability(job["reporting_job_id"])
    result = service.download_available(job["reporting_job_id"])
    rejection_path = next(manager.root.glob("reporting_rejections/**/rejection.json"))
    rejection = read_json(rejection_path)

    assert result["reports"][0]["latest_rejection"]["truncated"] is True
    assert rejection["response_byte_size"] == len(payload)
    assert rejection["response_sha256"] == hashlib.sha256(payload).hexdigest()
    assert rejection["quarantined_byte_size"] == 12
    assert rejection["diagnostic_limit_bytes"] == 12
    assert rejection["truncated"] is True
    assert (rejection_path.parent / "official_response.bin").read_bytes() == payload[:12]


@pytest.mark.parametrize(
    ("download", "expected_code"),
    [
        (
            ReportDownload(
                b'{"error":{"code":403}}',
                content_type="application/json; charset=UTF-8",
            ),
            "OFFICIAL_ERROR_PAYLOAD",
        ),
        (
            ReportDownload(b"<html>denied</html>", content_type="text/html"),
            "UNEXPECTED_HTML_RESPONSE",
        ),
        (
            ReportDownload(b"not-csv", content_type="image/png"),
            "UNEXPECTED_CONTENT_TYPE",
        ),
        (
            ReportDownload(b"not-gzip", content_type="text/csv", content_encoding="gzip"),
            "TRANSPORT_CONTENT_DECODING_FAILED",
        ),
        (
            ReportDownload(b"compressed", content_type="text/csv", content_encoding="br"),
            "UNSUPPORTED_CONTENT_ENCODING",
        ),
    ],
)
def test_transport_and_report_format_failures_have_precise_safe_codes(
    tmp_path: Path,
    download: ReportDownload,
    expected_code: str,
) -> None:
    manager, _, backend, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    item = report(f"failure-{expected_code.lower()}")
    backend.reports_pages = [{"reports": [item]}]
    backend.downloads[item["downloadUrl"]] = download

    service.refresh_availability(job["reporting_job_id"])
    result = service.download_available(job["reporting_job_id"])

    assert result["reports"][0]["failure_reason_code"] == expected_code
    assert result["reports"][0]["retry_available"] is True
    assert manager.list_datasets() == []
    rejection = read_json(next(manager.root.glob("reporting_rejections/**/rejection.json")))
    assert rejection["failure_code"] == expected_code
    assert rejection["failure_summary"]
    assert "not-gzip" not in json.dumps(rejection)


def test_gzip_transport_is_decoded_after_exact_response_is_preserved(
    tmp_path: Path,
) -> None:
    manager, _, backend, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    item = report("gzip-report")
    csv_payload = valid_csv("gzip-preserved")
    exact_response = gzip.compress(csv_payload)
    backend.reports_pages = [{"reports": [item]}]
    backend.downloads[item["downloadUrl"]] = ReportDownload(
        exact_response,
        content_type="application/octet-stream",
        content_encoding="gzip",
    )

    service.refresh_availability(job["reporting_job_id"])
    result = service.download_available(job["reporting_job_id"])
    detail = manager.dataset_detail(result["dataset_ids"][0])
    dataset_root = manager.root / "datasets" / result["dataset_ids"][0].replace(":", "_")

    assert result["status"] == "COMPLETE"
    assert (dataset_root / "raw" / "official_response.bin").read_bytes() == exact_response
    assert (dataset_root / "raw" / "official_report.csv").read_bytes() == csv_payload
    assert detail["source_descriptor"]["source_sha256"] == hashlib.sha256(exact_response).hexdigest()
    assert detail["source_descriptor"]["decoded_csv_sha256"] == hashlib.sha256(csv_payload).hexdigest()
    assert detail["source_descriptor"]["content_encoding_classification"] == "GZIP"


def test_failed_download_is_checkpointed_and_resumes_without_duplicate_job(
    tmp_path: Path,
) -> None:
    manager, _, backend, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    item = report("resume-report")
    backend.reports_pages = [{"reports": [item]}]
    backend.downloads[item["downloadUrl"]] = ProviderError("temporary", 503, retryable=False)
    service.refresh_availability(job["reporting_job_id"])
    partial = service.download_available(job["reporting_job_id"])
    assert partial["status"] == "PARTIAL"
    assert partial["next_action"] == "RESUME_DOWNLOAD"
    assert partial["reports"][0]["failure_reason_code"] == "DOWNLOAD_FAILED_BEFORE_BODY"
    resumed = service.download_available(job["reporting_job_id"])
    assert resumed["status"] == "COMPLETE"
    assert len(resumed["dataset_ids"]) == 1
    assert len(manager.list_datasets()) == 1
    assert backend.create_count == 1


def test_milestone_2_manual_targeted_and_bulk_coexist_in_one_secret_free_export(
    tmp_path: Path,
) -> None:
    manager, oauth, backend, service, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(service, studio_channel_id)
    item = report("export-report")
    backend.reports_pages = [{"reports": [item]}]
    backend.downloads[item["downloadUrl"]] = valid_csv("custom raw field")
    service.refresh_availability(job["reporting_job_id"])
    bulk_id = service.download_available(job["reporting_job_id"])["dataset_ids"][0]
    manual_content = (
        f"youtube_channel_id,video_id,observed_date,views\n"
        f"{CHANNEL_ID},manual-video,2026-07-25,0\n"
    )
    preview = manager.preview_import(studio_channel_id, "manual.csv", manual_content)
    manual_id = manager.confirm_import(
        studio_channel_id,
        "manual.csv",
        manual_content,
        preview["source_sha256"],
        "FULL",
    )["dataset"]["dataset_id"]
    live = LiveAcquisitionService(
        manager,
        oauth,
        lambda _connection_id: TinyTargetedProvider(),
        now=lambda: NOW,
        sleep=lambda _seconds: None,
    )
    targeted_id = live.collect(
        CONNECTION_ID,
        studio_channel_id,
        "2026-07-25",
        "2026-07-25",
        ["daily_metrics"],
        request_budget=10,
    )["dataset"]["dataset_id"]
    selected_ids = {manual_id, targeted_id, bulk_id}
    for dataset_id in selected_ids:
        detail = manager.dataset_detail(dataset_id)
        assert detail["manifest"]["data_status"] == "ACTIVE"
        assert detail["manifest"]["integrity_status"] == "VERIFIED"
        assert detail["coverage"]["dataset_id"] == dataset_id
        dataset_root = manager.root / "datasets" / dataset_id.replace(":", "_")
        assert (dataset_root / "normalized" / "missing_data.csv").is_file()
    history = manager.list_collection_jobs()
    assert {item["collection_type"] for item in history} >= {
        "MANUAL_IMPORT",
        "LIVE",
        "REPORTING_API",
    }
    assert selected_ids <= {
        item["result_dataset"]["dataset_id"]
        for item in history
        if item["result_dataset"]["dataset_id"]
    }
    exported = manager.create_export([manual_id, targeted_id, bulk_id])
    with zipfile.ZipFile(exported["zip_path"]) as archive:
        names = archive.namelist()
        bulk_names = [name for name in names if name.startswith("bulk_reports/")]
        assert len(bulk_names) == 1
        assert b"custom raw field" in archive.read(bulk_names[0])
        source_index = json.loads(archive.read("source_api_index.json"))
        manifest = json.loads(archive.read("manifest.json"))
        assert {
            item["dataset_id"] for item in manifest["source_datasets"]
        } == selected_ids
        assert {
            source_api
            for item in source_index["sources"]
            for source_api in item["source_apis"]
        } == {
            "MANUAL_IMPORT",
            "YOUTUBE_DATA_API",
            "YOUTUBE_ANALYTICS_API",
            "YOUTUBE_REPORTING_API",
        }
        dictionary = archive.read("data_dictionary.csv").decode()
        assert "custom_field" in dictionary
        all_bytes = b"".join(archive.read(name) for name in names)
        assert b"SYNTHETIC_ACCESS_TOKEN" not in all_bytes
        assert str(manager.root).encode() not in all_bytes


def test_reporting_http_and_owner_ui_use_safe_canonical_boundaries(tmp_path: Path) -> None:
    manager, oauth, backend, reporting, studio_channel_id = setup_reporting(tmp_path)
    server = LearningDataManagerServer(
        ("127.0.0.1", 0),
        manager,
        oauth=oauth,
        reporting=reporting,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        def call(path, body=None):
            request = urllib.request.Request(
                base + path,
                data=json.dumps(body).encode() if body is not None else None,
                headers={"Content-Type": "application/json"},
                method="POST" if body is not None else "GET",
            )
            with urllib.request.urlopen(request) as response:
                return json.loads(response.read())

        discovery = call("/api/reporting/discover", {
            "connection_id": CONNECTION_ID,
            "request_budget": 10,
        })
        assert len(discovery["report_types"]) == 2
        created = call("/api/reporting/jobs", {
            "connection_id": CONNECTION_ID,
            "studio_channel_id": studio_channel_id,
            "report_type_id": "channel_basic_a3",
            "start_date": "2026-07-01",
            "end_date": "2026-07-25",
            "request_budget": 10,
        })
        jobs = call("/api/reporting/jobs")["jobs"]
        assert jobs[0]["reporting_job_id"] == created["reporting_job_id"]
        for counter in (
            "logical_download_operations",
            "protected_http_attempts",
            "token_refresh_requests",
            "auth_refresh_replays",
            "provider_retries",
            "validation_rejections",
        ):
            assert counter in jobs[0]
        serialized = json.dumps(jobs)
        assert "downloadUrl" not in serialized
        assert "SYNTHETIC_ACCESS_TOKEN" not in serialized
        assert str(manager.root) not in serialized
        with urllib.request.urlopen(base) as response:
            html = response.read().decode()
        assert "Bulk Reporting" in html
        assert "remote report-type IDs manually" not in html
        assert backend.create_count == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_rejection_api_and_logs_expose_only_safe_diagnostic_summary(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager, oauth, backend, reporting, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(reporting, studio_channel_id)
    item = report("api-rejected")
    item["downloadUrl"] += "?signature=SIGNED_SECRET"
    raw_marker = b"RAW_RESPONSE_MUST_NOT_APPEAR"
    backend.reports_pages = [{"reports": [item]}]
    backend.downloads[item["downloadUrl"]] = ReportDownload(
        raw_marker,
        content_type="application/json",
    )
    reporting.refresh_availability(job["reporting_job_id"])
    reporting.download_available(job["reporting_job_id"])
    server = LearningDataManagerServer(
        ("127.0.0.1", 0),
        manager,
        oauth=oauth,
        reporting=reporting,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/api/reporting/jobs") as response:
            reporting_payload = response.read().decode()
        with urllib.request.urlopen(base + "/api/jobs") as response:
            history_payload = response.read().decode()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    combined = reporting_payload + history_payload + capsys.readouterr().out
    assert "OFFICIAL_ERROR_PAYLOAD" in reporting_payload
    assert "Download rejected during validation" not in reporting_payload
    assert "RAW_RESPONSE_MUST_NOT_APPEAR" not in combined
    assert "SIGNED_SECRET" not in combined
    assert "SYNTHETIC_ACCESS_TOKEN" not in combined
    assert str(manager.root) not in combined
    assert "download_url" not in combined
    assert "latest_rejection" in history_payload


def test_reporting_job_history_is_responsive_and_console_clean(tmp_path: Path) -> None:
    browser_api = pytest.importorskip("playwright.sync_api")
    manager, oauth, backend, reporting, studio_channel_id = setup_reporting(tmp_path)
    job = create_job(reporting, studio_channel_id)
    item = report("browser-rejected")
    raw_marker = b"RAW_BROWSER_MARKER"
    backend.reports_pages = [{"reports": [item]}]
    backend.downloads[item["downloadUrl"]] = ReportDownload(
        raw_marker,
        content_type="application/json",
    )
    reporting.refresh_availability(job["reporting_job_id"])
    reporting.download_available(job["reporting_job_id"])
    server = LearningDataManagerServer(
        ("127.0.0.1", 0),
        manager,
        oauth=oauth,
        reporting=reporting,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    external_requests: list[str] = []
    errors: list[str] = []
    try:
        with browser_api.sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={"width": 1600, "height": 900})
            page.on(
                "request",
                lambda request: external_requests.append(request.url)
                if not request.url.startswith(base) else None,
            )
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.goto(base)
            page.get_by_role("button", name="Bulk Reporting", exact=True).click()
            card = page.locator("[data-reporting-job-card]")
            assert card.count() == 1
            assert card.get_by_text("YouTube Reporting API", exact=True).is_visible()
            assert card.locator(".badge").get_by_text("Partial", exact=True).is_visible()
            assert card.get_by_text("Download rejected during validation", exact=True).is_visible()
            assert card.get_by_text("OFFICIAL_ERROR_PAYLOAD", exact=True).is_visible()
            assert card.get_by_text("Yes", exact=True).is_visible()
            for label in (
                "Logical downloads",
                "Protected attempts",
                "Token refreshes",
                "Auth replays",
                "Provider retries",
                "Validation rejections",
            ):
                assert card.get_by_text(label, exact=True).is_visible()
            assert card.get_by_role("button", name="Resume download", exact=True).is_visible()
            desktop = page.evaluate("() => ({scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth})")
            assert desktop["scroll"] <= desktop["client"]
            page.set_viewport_size({"width": 390, "height": 844})
            mobile = page.evaluate("() => ({scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth})")
            assert mobile["scroll"] <= mobile["client"]
            assert card.is_visible()
            assert str(manager.root) not in page.locator("main").inner_text()
            assert raw_marker.decode() not in page.locator("main").inner_text()
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert external_requests == []
    assert errors == []
