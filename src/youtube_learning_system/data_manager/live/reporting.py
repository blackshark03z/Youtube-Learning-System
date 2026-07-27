from __future__ import annotations

import csv
import gzip
import hashlib
import io
import os
import re
import shutil
import tempfile
import time
import urllib.parse
import zlib
from dataclasses import dataclass, replace
from datetime import date as calendar_date
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

import requests

from ...common import canonical_json, stable_id, utc_iso
from ...storage import read_json, write_json
from ..contracts import CONTRACT_VERSION
from ..service import DataManagerService, portable_row_count
from .oauth import OAuthService
from .provider import ProviderError


REPORTING_ROOT = "https://youtubereporting.googleapis.com/v1"
REPORTING_SCOPE = "https://www.googleapis.com/auth/yt-analytics.readonly"
SAFE_ID = re.compile(r"[^A-Za-z0-9._-]+")
MONETARY_MARKERS = ("revenue", "monetary", "estimated_ad", "gross_revenue")
DEFAULT_REJECTION_DIAGNOSTIC_LIMIT = 1024 * 1024
ALLOWED_REPORT_CONTENT_TYPES = {
    "application/csv",
    "application/octet-stream",
    "text/csv",
    "text/plain",
}


@dataclass(frozen=True)
class ReportDownload:
    exact_response_bytes: bytes
    content_type: str | None = None
    content_encoding: str | None = None
    protected_http_attempts: int = 1
    token_refresh_requests: int = 0
    auth_refresh_replays: int = 0
    provider_retries: int = 0
    logical_download_operations: int = 1
    offline_quarantine_replay: bool = False


class ReportValidationError(ValueError):
    def __init__(self, code: str, summary: str):
        super().__init__(summary)
        self.code = code
        self.summary = summary


class ReportingTransportError(ProviderError):
    def __init__(self, code: str, summary: str, status: int | None = None):
        super().__init__(summary, status=status)
        self.code = code
        self.summary = summary


def _normalize_reporting_calendar_date(value: Any) -> str:
    if not isinstance(value, str):
        raise ReportValidationError(
            "INVALID_DATE_VALUE",
            "The CSV contains an invalid reporting date.",
        )
    if re.fullmatch(r"[0-9]{8}", value):
        year, month, day = int(value[:4]), int(value[4:6]), int(value[6:8])
    elif re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        year, month, day = int(value[:4]), int(value[5:7]), int(value[8:10])
    else:
        raise ReportValidationError(
            "INVALID_DATE_VALUE",
            "The CSV contains an invalid reporting date.",
        )
    try:
        return calendar_date(year, month, day).isoformat()
    except ValueError as error:
        raise ReportValidationError(
            "INVALID_DATE_VALUE",
            "The CSV contains an invalid reporting date.",
        ) from error


class ReportingProvider(Protocol):
    request_count: int

    def list_report_types(self, page_token: str | None = None) -> dict[str, Any]: ...
    def list_jobs(self, page_token: str | None = None) -> dict[str, Any]: ...
    def create_job(self, report_type_id: str) -> dict[str, Any]: ...
    def list_reports(
        self,
        job_id: str,
        start_date: str,
        end_date: str,
        page_token: str | None = None,
    ) -> dict[str, Any]: ...
    def download_report(self, download_url: str) -> ReportDownload: ...


class GoogleReportingProvider:
    """Official, read-only YouTube Reporting API adapter."""

    def __init__(
        self,
        oauth: OAuthService,
        connection_id: str,
        session: requests.Session | None = None,
    ):
        self.oauth = oauth
        self.connection_id = connection_id
        self.session = session or requests.Session()
        self.request_count = 0
        self.budgeted_request_count = 0
        self.logical_download_operations = 0
        self.auth_refresh_replays = 0
        self.retry_count = 0
        self.request_limit: int | None = None
        self.oauth_request_count_at_start = getattr(oauth.transport, "request_count", 0)

    @property
    def oauth_request_count(self) -> int:
        return (
            getattr(self.oauth.transport, "request_count", 0)
            - self.oauth_request_count_at_start
        )

    @property
    def protected_http_attempts(self) -> int:
        return self.request_count

    @property
    def token_refresh_requests(self) -> int:
        return self.oauth_request_count

    @property
    def provider_retries(self) -> int:
        return self.retry_count

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        stream: bool = False,
    ) -> requests.Response:
        try:
            token_accessor = getattr(self.oauth, "access_token_for_request", None)
            token = (
                token_accessor(self.connection_id)
                if callable(token_accessor)
                else self.oauth.access_token(self.connection_id)
            )
        except Exception:
            raise ReportingTransportError(
                "AUTH_REFRESH_FAILED",
                "OAuth token refresh failed before the protected request.",
            ) from None
        response = self._dispatch(method, url, token, params, json_body, stream)
        if response.status_code == 401:
            response.close()
            try:
                token = self.oauth.refresh_access_token(self.connection_id)
            except Exception:
                raise ReportingTransportError(
                    "AUTH_REFRESH_FAILED",
                    "OAuth token refresh failed after an unauthorized response.",
                    status=401,
                ) from None
            response = self._dispatch(
                method,
                url,
                token,
                params,
                json_body,
                stream,
                auth_refresh_replay=True,
            )
            if response.status_code == 401:
                response.close()
                raise ReportingTransportError(
                    "AUTH_REPLAY_UNAUTHORIZED",
                    "The protected request remained unauthorized after one token refresh.",
                    status=401,
                )
        if response.status_code in {408, 429} or response.status_code >= 500:
            response.close()
            raise ProviderError(
                "official YouTube Reporting request is retryable",
                response.status_code,
                retryable=True,
            )
        if response.status_code in {401, 403}:
            response.close()
            raise ProviderError(
                "official YouTube Reporting authorization failed",
                response.status_code,
                unsupported=True,
            )
        if response.status_code >= 400:
            response.close()
            raise ProviderError(
                "official YouTube Reporting request was rejected",
                response.status_code,
                unsupported=True,
            )
        return response

    def _dispatch(
        self,
        method: str,
        url: str,
        token: str,
        params: dict[str, Any] | None,
        json_body: dict[str, Any] | None,
        stream: bool,
        *,
        auth_refresh_replay: bool = False,
    ) -> requests.Response:
        if (
            not auth_refresh_replay
            and self.request_limit is not None
            and self.budgeted_request_count >= self.request_limit
        ):
            raise ValueError("Reporting request budget exhausted")
        if not auth_refresh_replay:
            self.budgeted_request_count += 1
        self.request_count += 1
        if auth_refresh_replay:
            self.auth_refresh_replays += 1
        return self.session.request(
            method,
            url,
            params=params,
            json=json_body,
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
            stream=stream,
        )

    def _json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload = self._request(
            method,
            f"{REPORTING_ROOT}/{path}",
            params=params,
            json_body=json_body,
        ).json()
        if not isinstance(payload, dict):
            raise ProviderError("official YouTube Reporting response was not an object")
        return payload

    def list_report_types(self, page_token: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"pageSize": 100}
        if page_token:
            params["pageToken"] = page_token
        return self._json("GET", "reportTypes", params=params)

    def list_jobs(self, page_token: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"pageSize": 100, "includeSystemManaged": "false"}
        if page_token:
            params["pageToken"] = page_token
        return self._json("GET", "jobs", params=params)

    def create_job(self, report_type_id: str) -> dict[str, Any]:
        return self._json(
            "POST",
            "jobs",
            json_body={"reportTypeId": report_type_id},
        )

    def list_reports(
        self,
        job_id: str,
        start_date: str,
        end_date: str,
        page_token: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "pageSize": 100,
            "startTimeAtOrAfter": f"{start_date}T00:00:00Z",
            "startTimeBefore": f"{end_date}T23:59:59Z",
        }
        if page_token:
            params["pageToken"] = page_token
        return self._json(
            "GET",
            f"jobs/{urllib.parse.quote(job_id, safe='')}/reports",
            params=params,
        )

    def download_report(self, download_url: str) -> ReportDownload:
        parsed = urllib.parse.urlsplit(download_url)
        if (
            parsed.scheme != "https"
            or parsed.hostname != "youtubereporting.googleapis.com"
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError("Reporting download URL is not an official endpoint")
        protected_before = self.protected_http_attempts
        refresh_before = self.token_refresh_requests
        replay_before = self.auth_refresh_replays
        response = self._request("GET", download_url, stream=True)
        try:
            exact_bytes = response.raw.read(decode_content=False)
            return ReportDownload(
                exact_response_bytes=exact_bytes,
                content_type=response.headers.get("Content-Type"),
                content_encoding=response.headers.get("Content-Encoding"),
                protected_http_attempts=(
                    self.protected_http_attempts - protected_before
                ),
                token_refresh_requests=(
                    self.token_refresh_requests - refresh_before
                ),
                auth_refresh_replays=self.auth_refresh_replays - replay_before,
            )
        finally:
            response.close()


class ReportingService:
    def __init__(
        self,
        data_manager: DataManagerService,
        oauth: OAuthService,
        provider_factory: Callable[[str], ReportingProvider],
        now: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rejection_diagnostic_limit: int = DEFAULT_REJECTION_DIAGNOSTIC_LIMIT,
    ):
        self.data_manager = data_manager
        self.oauth = oauth
        self.provider_factory = provider_factory
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.sleep = sleep
        self.root = data_manager.root
        if rejection_diagnostic_limit < 1:
            raise ValueError("rejection diagnostic limit must be positive")
        self.rejection_diagnostic_limit = rejection_diagnostic_limit

    def _timestamp(self) -> str:
        return utc_iso(self.now())

    def _require_scope(self, connection_id: str) -> dict[str, Any]:
        connection = self.oauth.connection(connection_id)
        if connection["status"] != "ACTIVE":
            raise ValueError("OAuth connection is not active")
        if REPORTING_SCOPE not in connection.get("granted_scopes", []):
            raise ValueError(f"YouTube Reporting requires scope {REPORTING_SCOPE}")
        return connection

    @staticmethod
    def _safe_report_type(item: dict[str, Any]) -> bool:
        report_id = str(item.get("id", ""))
        text = f"{report_id} {item.get('name', '')}".casefold()
        return (
            bool(report_id)
            and report_id.startswith(("channel_", "playlist_"))
            and not bool(item.get("systemManaged"))
            and not any(marker in text for marker in MONETARY_MARKERS)
        )

    def discover_report_types(
        self,
        connection_id: str,
        request_budget: int = 10,
    ) -> dict[str, Any]:
        self._require_scope(connection_id)
        provider = self.provider_factory(connection_id)
        types: list[dict[str, Any]] = []
        token = None
        while True:
            payload = self._call(provider, request_budget, lambda: provider.list_report_types(token))
            for item in payload.get("reportTypes", []):
                if self._safe_report_type(item):
                    types.append({
                        "report_type_id": str(item["id"]),
                        "name": str(item.get("name") or item["id"]),
                        "description": (
                            "Official non-monetary channel bulk report. "
                            "Fields remain factual and un-interpreted."
                        ),
                    })
            token = payload.get("nextPageToken")
            if not token:
                break
        result = {
            "connection_id": connection_id,
            "required_scope": REPORTING_SCOPE,
            "scope_compatible": True,
            "report_types": sorted(types, key=lambda item: (item["name"], item["report_type_id"])),
            "discovered_at": self._timestamp(),
            "request_count": provider.request_count,
            "retry_count": getattr(provider, "retry_count", 0),
            "oauth_request_count": getattr(provider, "oauth_request_count", 0),
            **self._provider_counter_values(provider),
        }
        path = self.root / "reporting_discovery" / f"{connection_id.replace(':', '_')}.json"
        write_json(path, result)
        return result

    def create_or_reuse_job(
        self,
        connection_id: str,
        studio_channel_id: str,
        report_type_id: str,
        start_date: str,
        end_date: str,
        request_budget: int = 10,
    ) -> dict[str, Any]:
        self._require_scope(connection_id)
        channel = self.data_manager._channel(studio_channel_id)
        if (
            channel.get("live_connection") is None
            or channel["live_connection"]["authorized_account_scope"] != connection_id
        ):
            raise ValueError("authorized connection does not match selected channel")
        self._validate_dates(start_date, end_date)
        discovery_path = self.root / "reporting_discovery" / f"{connection_id.replace(':', '_')}.json"
        if not discovery_path.exists():
            raise ValueError("discover supported Reporting report types first")
        discovery = read_json(discovery_path)
        allowed = {item["report_type_id"]: item for item in discovery["report_types"]}
        if report_type_id not in allowed:
            raise ValueError("selected Reporting report type is unavailable or excluded")
        local_id = stable_id(
            "reporting_job",
            connection_id,
            studio_channel_id,
            report_type_id,
        )
        state_path = self._state_path(local_id)
        if state_path.exists():
            state = read_json(state_path)
            state["requested_date_range"] = {
                "start_date": start_date,
                "end_date": end_date,
            }
            write_json(state_path, state)
            return self._public_state(state, reused=True)
        provider = self.provider_factory(connection_id)
        remote_jobs: list[dict[str, Any]] = []
        token = None
        while True:
            payload = self._call(provider, request_budget, lambda: provider.list_jobs(token))
            remote_jobs.extend(payload.get("jobs", []))
            token = payload.get("nextPageToken")
            if not token:
                break
        matches = [
            item for item in remote_jobs
            if item.get("reportTypeId") == report_type_id and not item.get("systemManaged")
        ]
        remote = matches[0] if matches else self._call(
            provider,
            request_budget,
            lambda: provider.create_job(report_type_id),
        )
        timestamp = self._timestamp()
        state = {
            "schema_name": "youtube_reporting_job_state",
            "schema_version": "1.0.0",
            "reporting_job_id": local_id,
            "connection_id": connection_id,
            "studio_channel_id": studio_channel_id,
            "external_youtube_channel_id": channel["channel"]["external_youtube_channel_id"],
            "report_type": allowed[report_type_id],
            "remote_job_id": str(remote["id"]),
            "remote_job_created_at": remote.get("createTime"),
            "requested_date_range": {
                "start_date": start_date,
                "end_date": end_date,
            },
            "status": "JOB_CREATED",
            "reports": [],
            "dataset_ids": [],
            "duplicate_reports_skipped": 0,
            "malformed_reports_rejected": 0,
            "validation_rejection_count": 0,
            "request_count": provider.request_count,
            "retry_count": getattr(provider, "retry_count", 0),
            "oauth_request_count": getattr(provider, "oauth_request_count", 0),
            **self._provider_counter_values(provider),
            "counter_history_complete": True,
            "polling_stopped": False,
            "created_at": timestamp,
            "updated_at": timestamp,
        }
        write_json(state_path, state)
        return self._public_state(state, reused=bool(matches))

    def list_jobs(self) -> list[dict[str, Any]]:
        return [
            self._public_state(read_json(path))
            for path in sorted((self.root / "reporting_jobs").glob("*/state.json"))
        ]

    def refresh_availability(
        self,
        reporting_job_id: str,
        request_budget: int = 10,
    ) -> dict[str, Any]:
        state_path, state = self._load_state(reporting_job_id)
        self._require_scope(state["connection_id"])
        provider = self.provider_factory(state["connection_id"])
        reports: dict[str, dict[str, Any]] = {
            item["remote_report_id"]: item for item in state["reports"]
        }
        fetched: dict[str, dict[str, Any]] = {}
        token = None
        try:
            while True:
                payload = self._call(
                    provider,
                    request_budget,
                    lambda: provider.list_reports(
                        state["remote_job_id"],
                        state["requested_date_range"]["start_date"],
                        state["requested_date_range"]["end_date"],
                        token,
                    ),
                )
                for item in payload.get("reports", []):
                    report_id = str(item.get("id", ""))
                    download_url = str(item.get("downloadUrl", ""))
                    if not report_id or not download_url:
                        continue
                    fetched[report_id] = {
                        "remote_report_id": report_id,
                        "create_time": item.get("createTime"),
                        "start_time": item.get("startTime"),
                        "end_time": item.get("endTime"),
                        "download_url": download_url,
                        "status": "AVAILABLE",
                        "dataset_id": None,
                        "checksum": None,
                        "row_count": None,
                        "retry_available": True,
                        "validation_rejection_count": 0,
                    }
                token = payload.get("nextPageToken")
                if not token:
                    break
        except ProviderError as error:
            state["status"] = "UNAVAILABLE" if error.unsupported else "FAILED"
            state["failure_summary"] = (
                "Reporting API permission or report availability failed."
                if error.unsupported
                else "Reporting API availability check failed after bounded retries."
            )
            self._record_provider_counters(state, provider)
            state["updated_at"] = self._timestamp()
            write_json(state_path, state)
            return self._public_state(state)
        best_by_period: dict[tuple[str, str], dict[str, Any]] = {}
        for item in fetched.values():
            period = (str(item.get("start_time")), str(item.get("end_time")))
            current = best_by_period.get(period)
            if current is None or str(item.get("create_time")) > str(current.get("create_time")):
                best_by_period[period] = item
        state["duplicate_reports_skipped"] += len(fetched) - len(best_by_period)
        for item in best_by_period.values():
            reports.setdefault(item["remote_report_id"], item)
        state["reports"] = sorted(reports.values(), key=lambda item: item["remote_report_id"])
        state["status"] = (
            "WAITING_FOR_REPORT"
            if not state["reports"]
            else "COMPLETE"
            if all(item["status"] == "DOWNLOADED" for item in state["reports"])
            else "REPORT_AVAILABLE"
        )
        state["polling_stopped"] = False
        self._record_provider_counters(state, provider)
        state["updated_at"] = self._timestamp()
        write_json(state_path, state)
        return self._public_state(state)

    def download_available(
        self,
        reporting_job_id: str,
        max_reports: int = 1,
        request_budget: int = 10,
    ) -> dict[str, Any]:
        if max_reports < 1 or max_reports > 10:
            raise ValueError("max_reports must be between 1 and 10")
        state_path, state = self._load_state(reporting_job_id)
        self._require_scope(state["connection_id"])
        pending = [item for item in state["reports"] if item["status"] != "DOWNLOADED"]
        if not pending:
            return self._public_state(state)
        provider = self.provider_factory(state["connection_id"])
        state["status"] = "DOWNLOADING"
        state["updated_at"] = self._timestamp()
        write_json(state_path, state)
        completed = 0
        for report in pending[:min(max_reports, request_budget)]:
            download: ReportDownload | None = None
            operation_before = self._provider_counter_values(provider)
            try:
                download = self._call(
                    provider,
                    request_budget,
                    lambda report=report: provider.download_report(report["download_url"]),
                    logical_download=True,
                )
                operation_after = self._provider_counter_values(provider)
                download = replace(
                    download,
                    protected_http_attempts=(
                        operation_after["protected_http_attempts"]
                        - operation_before["protected_http_attempts"]
                    ),
                    token_refresh_requests=(
                        operation_after["token_refresh_requests"]
                        - operation_before["token_refresh_requests"]
                    ),
                    auth_refresh_replays=(
                        operation_after["auth_refresh_replays"]
                        - operation_before["auth_refresh_replays"]
                    ),
                    provider_retries=(
                        operation_after["provider_retries"]
                        - operation_before["provider_retries"]
                    ),
                )
                report_bytes = self._decode_and_validate_transport(download)
                dataset = self._publish_report_dataset(
                    state,
                    report,
                    download,
                    report_bytes,
                )
            except ReportValidationError as error:
                report["validation_rejection_count"] = (
                    int(report.get("validation_rejection_count", 0)) + 1
                )
                state["validation_rejection_count"] = (
                    int(state.get("validation_rejection_count", 0)) + 1
                )
                state["validation_rejections"] = (
                    int(state.get("validation_rejections", 0)) + 1
                )
                report["status"] = "DOWNLOAD_REJECTED_VALIDATION"
                report["failure_summary"] = error.summary
                report["failure_reason_code"] = error.code
                report["retry_available"] = True
                if download is not None:
                    rejection = self._preserve_rejected_report(
                        state,
                        report,
                        download,
                    )
                    report["checksum"] = rejection["response_sha256"]
                    report["rejection_recorded"] = True
                    report["latest_rejection"] = self._public_rejection(rejection)
                    report.setdefault("rejection_ids", []).append(
                        rejection["rejection_id"]
                    )
                state["malformed_reports_rejected"] += 1
                state["status"] = "PARTIAL"
                self._record_provider_counters(state, provider)
                state["updated_at"] = self._timestamp()
                write_json(state_path, state)
                return self._public_state(state)
            except (ProviderError, ValueError) as error:
                report["status"] = "FAILED"
                report["failure_summary"] = (
                    error.summary
                    if isinstance(error, ReportingTransportError)
                    else "Official report download failed before a complete body was available."
                )
                report["failure_reason_code"] = self._failure_reason_code(
                    error,
                    before_body=download is None,
                )
                report["retry_available"] = True
                state["status"] = "PARTIAL"
                self._record_provider_counters(state, provider)
                state["updated_at"] = self._timestamp()
                write_json(state_path, state)
                return self._public_state(state)
            if dataset["deduplicated"]:
                state["duplicate_reports_skipped"] += 1
            report.update({
                "status": "DOWNLOADED",
                "dataset_id": dataset["dataset_id"],
                "checksum": dataset["source_sha256"],
                "row_count": dataset["row_count"],
                "retry_available": False,
                "failure_summary": None,
                "failure_reason_code": None,
            })
            if dataset["dataset_id"] not in state["dataset_ids"]:
                state["dataset_ids"].append(dataset["dataset_id"])
            completed += 1
            state["updated_at"] = self._timestamp()
            write_json(state_path, state)
        remaining = [item for item in state["reports"] if item["status"] != "DOWNLOADED"]
        state["status"] = "PARTIAL" if remaining else "COMPLETE"
        self._record_provider_counters(state, provider)
        state["updated_at"] = self._timestamp()
        write_json(state_path, state)
        result = self._public_state(state)
        result["downloaded_in_this_action"] = completed
        return result

    def replay_quarantined_response(
        self,
        reporting_job_id: str,
        remote_report_id: str,
        rejection_id: str,
    ) -> dict[str, Any]:
        state_path, state = self._load_state(reporting_job_id)
        report = next(
            (
                item
                for item in state["reports"]
                if item["remote_report_id"] == remote_report_id
            ),
            None,
        )
        if report is None:
            raise ValueError("Reporting report was not found")
        linked_rejections = set(report.get("rejection_ids", []))
        latest = report.get("latest_rejection")
        if isinstance(latest, dict):
            linked_rejections.add(str(latest.get("rejection_id", "")))
        if rejection_id not in linked_rejections:
            raise ValueError("Reporting rejection is not linked to the selected report")

        rejection_dir = (
            self.root
            / "reporting_rejections"
            / reporting_job_id.replace(":", "_")
            / self._portable_id(remote_report_id)
            / rejection_id.replace(":", "_")
        )
        record_path = rejection_dir / "rejection.json"
        if not record_path.exists():
            raise ValueError("Reporting rejection record was not found")
        record = read_json(record_path)
        expected_lineage = {
            "reporting_job_id": reporting_job_id,
            "remote_job_id": state["remote_job_id"],
            "remote_report_id": remote_report_id,
            "rejection_id": rejection_id,
        }
        if any(record.get(key) != value for key, value in expected_lineage.items()):
            raise ValueError("Reporting rejection lineage does not match")
        if record.get("truncated") or (
            int(record.get("quarantined_byte_size", -1))
            != int(record.get("response_byte_size", -2))
        ):
            raise ValueError("Reporting rejection does not contain a complete response")
        quarantine_filename = record.get("quarantine_filename")
        if quarantine_filename != "official_response.bin":
            raise ValueError("Reporting rejection evidence path is invalid")
        evidence_path = rejection_dir / quarantine_filename
        if not evidence_path.is_file():
            raise ValueError("Reporting rejection evidence was not found")
        exact_bytes = evidence_path.read_bytes()
        if len(exact_bytes) != int(record["response_byte_size"]):
            raise ValueError("Reporting rejection evidence size does not match")
        source_sha = hashlib.sha256(exact_bytes).hexdigest()
        if source_sha != record["response_sha256"]:
            raise ValueError("Reporting rejection evidence checksum does not match")

        expected_dataset_id = stable_id(
            "reporting_dataset",
            reporting_job_id,
            remote_report_id,
            source_sha,
        )
        if report.get("status") == "DOWNLOADED":
            if report.get("dataset_id") != expected_dataset_id:
                raise ValueError("Downloaded report lineage does not match replay evidence")
            dataset_dir = self.root / "datasets" / expected_dataset_id.replace(":", "_")
            if not dataset_dir.is_dir():
                raise ValueError("Downloaded report dataset is unavailable")
            result = self._public_state(state)
            result["offline_replay"] = {
                "status": "IDEMPOTENT",
                "rejection_id": rejection_id,
                "dataset_id": expected_dataset_id,
                "external_requests": 0,
            }
            return result

        encoding = {
            "GZIP": "gzip",
            "DEFLATE": "deflate",
            "IDENTITY": "identity",
            "NOT_PROVIDED": None,
        }.get(record.get("content_encoding_classification"))
        if record.get("content_encoding_classification") not in {
            "GZIP",
            "DEFLATE",
            "IDENTITY",
            "NOT_PROVIDED",
        }:
            raise ValueError("Reporting rejection encoding is not replayable")
        download = ReportDownload(
            exact_response_bytes=exact_bytes,
            content_type=record.get("safe_content_type"),
            content_encoding=encoding,
            protected_http_attempts=0,
            token_refresh_requests=0,
            auth_refresh_replays=0,
            provider_retries=0,
            logical_download_operations=0,
            offline_quarantine_replay=True,
        )
        report_bytes = self._decode_and_validate_transport(download)
        dataset = self._publish_report_dataset(
            state,
            report,
            download,
            report_bytes,
        )
        report.update({
            "status": "DOWNLOADED",
            "dataset_id": dataset["dataset_id"],
            "checksum": dataset["source_sha256"],
            "row_count": dataset["row_count"],
            "retry_available": False,
            "failure_summary": None,
            "failure_reason_code": None,
        })
        if dataset["dataset_id"] not in state["dataset_ids"]:
            state["dataset_ids"].append(dataset["dataset_id"])
        remaining = [
            item for item in state["reports"] if item["status"] != "DOWNLOADED"
        ]
        state["status"] = "PARTIAL" if remaining else "COMPLETE"
        state["updated_at"] = self._timestamp()
        write_json(state_path, state)
        result = self._public_state(state)
        result["offline_replay"] = {
            "status": "PUBLISHED" if not dataset["deduplicated"] else "IDEMPOTENT",
            "rejection_id": rejection_id,
            "dataset_id": dataset["dataset_id"],
            "external_requests": 0,
        }
        return result

    def stop_polling(self, reporting_job_id: str) -> dict[str, Any]:
        state_path, state = self._load_state(reporting_job_id)
        state["polling_stopped"] = True
        state["updated_at"] = self._timestamp()
        write_json(state_path, state)
        return self._public_state(state)

    def _publish_report_dataset(
        self,
        state: dict[str, Any],
        report: dict[str, Any],
        download: ReportDownload,
        report_bytes: bytes,
    ) -> dict[str, Any]:
        try:
            text = report_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise ReportValidationError(
                "TEXT_DECODING_FAILED",
                "The official response could not be decoded as UTF-8 CSV.",
            ) from error
        try:
            reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
            headers = reader.fieldnames or []
            rows = list(reader)
        except csv.Error as error:
            raise ReportValidationError(
                "MALFORMED_CSV",
                "The official response is not a strictly valid CSV document.",
            ) from error
        date_field = "date" if "date" in headers else "day" if "day" in headers else None
        channel_field = (
            "channel_id" if "channel_id" in headers
            else "channel" if "channel" in headers
            else None
        )
        if date_field is None or channel_field is None:
            raise ReportValidationError(
                "REQUIRED_IDENTITY_OR_DATE_FIELD_MISSING",
                "The CSV does not contain a supported channel identity and date contract.",
            )
        period_start, period_end_exclusive = self._report_period_bounds(report)
        expected_channel = state["external_youtube_channel_id"]
        dates: list[str] = []
        for row in rows:
            if row.get(channel_field) != expected_channel:
                raise ReportValidationError(
                    "CHANNEL_IDENTITY_MISMATCH",
                    "The CSV channel identity does not match the authorized channel.",
                )
            normalized_date = _normalize_reporting_calendar_date(
                row.get(date_field)
            )
            parsed_date = calendar_date.fromisoformat(normalized_date)
            if not period_start <= parsed_date < period_end_exclusive:
                raise ReportValidationError(
                    "DATE_IDENTITY_MISMATCH",
                    "The CSV reporting date falls outside the official report period.",
                )
            dates.append(normalized_date)
        row_count = portable_row_count("report.csv", report_bytes)
        if row_count != len(rows):
            raise ReportValidationError(
                "LOGICAL_ROW_COUNT_MISMATCH",
                "The CSV logical row count could not be verified.",
            )
        exact_bytes = download.exact_response_bytes
        source_sha = hashlib.sha256(exact_bytes).hexdigest()
        decoded_sha = hashlib.sha256(report_bytes).hexdigest()
        dataset_id = stable_id(
            "reporting_dataset",
            state["reporting_job_id"],
            report["remote_report_id"],
            source_sha,
        )
        dataset_dir = self.root / "datasets" / dataset_id.replace(":", "_")
        if dataset_dir.exists():
            manifest = read_json(dataset_dir / "dataset_manifest.json")
            return {
                "dataset_id": dataset_id,
                "source_sha256": source_sha,
                "row_count": manifest["row_count"],
                "deduplicated": True,
            }
        start_date = min(dates) if dates else period_start.isoformat()
        end_date = (
            max(dates)
            if dates
            else (period_end_exclusive - timedelta(days=1)).isoformat()
        )
        self._validate_dates(start_date, end_date)
        parent_dataset_id = state["dataset_ids"][-1] if state["dataset_ids"] else None
        timestamp = self._timestamp()
        report_type_id = state["report_type"]["report_type_id"]
        report_id = report["remote_report_id"]
        relative_bulk = (
            f"bulk_reports/{self._portable_id(report_type_id)}/"
            f"{self._portable_id(report_id)}.csv"
        )
        collection_job_id = stable_id(
            "reporting_collection_job",
            state["reporting_job_id"],
            report_id,
            source_sha,
        )
        connection_id = self.data_manager._channel(
            state["studio_channel_id"]
        )["live_connection_id"]
        job = self.data_manager.contracts.validate("collection_job_record", {
            "schema_name": "collection_job_record",
            "schema_version": CONTRACT_VERSION,
            "collection_job_id": collection_job_id,
            "owner_system": "learning-system",
            "connection_ids": [connection_id],
            "selected_studio_channel_ids": [state["studio_channel_id"]],
            "cohort_id": None,
            "requested_date_range": {
                "start_date": state["requested_date_range"]["start_date"],
                "end_date": state["requested_date_range"]["end_date"],
            },
            "requested_data_categories": [f"reporting:{report_type_id}"],
            "collection_mode": "INCREMENTAL" if parent_dataset_id else "FULL",
            "include_comments": False,
            "lifecycle_status": "COMPLETED",
            "created_at": state["created_at"],
            "started_at": timestamp,
            "completed_at": timestamp,
            "checkpoint_reference": (
                f"reporting_jobs/{state['reporting_job_id'].replace(':', '_')}/state.json"
            ),
            "quota_report": {
                "status": "WITHIN_LIMIT",
                "units_requested": None,
                "units_consumed": None,
                "partial_result": False,
            },
            "failure_summary": None,
            "result_dataset_ids": [dataset_id],
        })
        missing_csv = (
            "dataset_id,category,status,reason\n"
        ).encode("utf-8")
        daily_csv = b"youtube_channel_id,video_id,observed_date,views\n"
        videos_csv = b"youtube_channel_id,video_id,title,published_at\n"
        source_descriptor = {
            "schema_name": "youtube_reporting_source_descriptor",
            "schema_version": "1.0.0",
            "source_api": "YOUTUBE_REPORTING_API",
            "report_type_id": report_type_id,
            "remote_job_id": state["remote_job_id"],
            "remote_report_id": report_id,
            "official_start_date": start_date,
            "official_end_date": end_date,
            "source_sha256": source_sha,
            "byte_size": len(exact_bytes),
            "decoded_csv_sha256": decoded_sha,
            "decoded_byte_size": len(report_bytes),
            "safe_content_type": self._safe_content_type(download.content_type),
            "content_encoding_classification": self._content_encoding_classification(
                download.content_encoding
            ),
            "logical_row_count": row_count,
            "date_field": date_field,
            "channel_identity_field": channel_field,
            "portable_raw_path": relative_bulk,
        }
        reporting_coverage = {
            "schema_name": "youtube_reporting_coverage",
            "schema_version": "1.0.0",
            "source_api": "YOUTUBE_REPORTING_API",
            "report_type_id": report_type_id,
            "remote_job_state": state["status"],
            "reports_available": len(state["reports"]),
            "reports_downloaded": len(state["dataset_ids"]) + 1,
            "official_date_coverage": {
                "start_date": start_date,
                "end_date": end_date,
            },
            "logical_row_count": row_count,
            "unavailable_or_delayed_periods": [],
            "duplicate_reports_skipped": state["duplicate_reports_skipped"],
            "malformed_reports_rejected": state["malformed_reports_rejected"],
            "validation_rejection_count": state.get(
                "validation_rejection_count",
                0,
            ),
            "partial_download_status": False,
            "freshness": "CURRENT",
        }
        coverage = self.data_manager.contracts.validate("coverage_report", {
            "schema_name": "coverage_report",
            "schema_version": CONTRACT_VERSION,
            "coverage_report_id": stable_id("coverage_report", dataset_id),
            "dataset_id": dataset_id,
            "data_access_classification": "OWNED_AUTHORIZED",
            "requested_data_categories": [f"reporting:{report_type_id}"],
            "collected_data_categories": [f"reporting:{report_type_id}"],
            "unavailable_data_categories": [],
            "unsupported_data_categories": [],
            "permission_failures": [],
            "partial_collections": [],
            "channel_coverage": [{
                "studio_channel_id": state["studio_channel_id"],
                "video_count": len({row.get("video_id") for row in rows if row.get("video_id")}),
                "date_range": {"start_date": start_date, "end_date": end_date},
                "row_count": row_count,
            }],
            "row_count": row_count,
            "freshness_status": "CURRENT",
            "metric_availability": [{
                "category": f"reporting:{report_type_id}",
                "status": "COLLECTED",
                "zero_value_count": sum(
                    1 for row in rows for value in row.values() if value == "0"
                ),
            }],
            "warnings": [],
            "collection_errors": [],
            "created_at": timestamp,
        })
        manifest = self.data_manager.contracts.validate("dataset_manifest", {
            "schema_name": "dataset_manifest",
            "schema_version": CONTRACT_VERSION,
            "dataset_id": dataset_id,
            "producing_system": "learning-system",
            "dataset_type": "OWNED_CHANNEL_DATASET",
            "included_channels": [{
                "studio_channel_id": state["studio_channel_id"],
                "channel_classification": "OWNED_CHANNEL",
            }],
            "source_classifications": ["OWNED_AUTHORIZED"],
            "data_access_classification": "OWNED_AUTHORIZED",
            "data_categories": [f"reporting:{report_type_id}"],
            "collection_period": {"start_date": start_date, "end_date": end_date},
            "collected_at": timestamp,
            "data_date_range": {"start_date": start_date, "end_date": end_date},
            "record_schema_id": "youtube_reporting_raw_bulk/1.0.0",
            "file_count": 5,
            "row_count": row_count,
            "completeness_status": "EMPTY" if row_count == 0 else "COMPLETE",
            "freshness_status": "CURRENT",
            "missing_data": [],
            "collection_job_ids": [collection_job_id],
            "content_sha256": source_sha,
            "integrity_status": "VERIFIED",
            "data_status": "ACTIVE",
            "parent_dataset_id": parent_dataset_id,
        })
        execution = {
            "schema_name": "youtube_reporting_execution",
            "schema_version": "1.0.0",
            "source_api": "YOUTUBE_REPORTING_API",
            "logical_download_operations": download.logical_download_operations,
            "protected_http_attempts": download.protected_http_attempts,
            "token_refresh_requests": download.token_refresh_requests,
            "auth_refresh_replays": download.auth_refresh_replays,
            "provider_retries": download.provider_retries,
            "validation_rejections": 0,
            "request_count": download.protected_http_attempts,
            "retry_count": download.provider_retries,
            "offline_quarantine_replay": download.offline_quarantine_replay,
            "status": "COMPLETED",
            "completed_at": timestamp,
        }
        datasets_root = self.root / "datasets"
        datasets_root.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(
            prefix=f".{dataset_dir.name}.",
            dir=datasets_root,
        ))
        try:
            (temporary / "raw").mkdir(parents=True)
            bulk_path = temporary / "normalized" / relative_bulk
            bulk_path.parent.mkdir(parents=True)
            (temporary / "raw" / "official_response.bin").write_bytes(exact_bytes)
            (temporary / "raw" / "official_report.csv").write_bytes(report_bytes)
            bulk_path.write_bytes(report_bytes)
            (temporary / "normalized" / "daily_metrics.csv").write_bytes(daily_csv)
            (temporary / "normalized" / "videos.csv").write_bytes(videos_csv)
            (temporary / "normalized" / "missing_data.csv").write_bytes(missing_csv)
            write_json(temporary / "dataset_manifest.json", manifest)
            write_json(temporary / "coverage_report.json", coverage)
            write_json(temporary / "reporting_coverage.json", reporting_coverage)
            write_json(temporary / "collection_job.json", job)
            write_json(temporary / "source_descriptor.json", source_descriptor)
            write_json(temporary / "reporting_execution.json", execution)
            os.replace(temporary, dataset_dir)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
        return {
            "dataset_id": dataset_id,
            "source_sha256": source_sha,
            "row_count": row_count,
            "deduplicated": False,
        }

    def _call(
        self,
        provider: ReportingProvider,
        request_budget: int,
        function: Callable[[], Any],
        *,
        logical_download: bool = False,
    ) -> Any:
        if request_budget < 1 or request_budget > 100:
            raise ValueError("request_budget must be between 1 and 100")
        setattr(provider, "request_limit", request_budget)
        attempt = 0
        logical_recorded = False
        while True:
            budgeted_count = getattr(
                provider,
                "budgeted_request_count",
                provider.request_count,
            )
            if budgeted_count >= request_budget:
                raise ValueError("Reporting request budget exhausted")
            if logical_download and not logical_recorded:
                setattr(
                    provider,
                    "logical_download_operations",
                    getattr(provider, "logical_download_operations", 0) + 1,
                )
                logical_recorded = True
            try:
                return function()
            except ProviderError as error:
                if not error.retryable or attempt >= 2:
                    raise
                attempt += 1
                setattr(
                    provider,
                    "retry_count",
                    getattr(provider, "retry_count", 0) + 1,
                )
                self.sleep(2 ** (attempt - 1))

    @staticmethod
    def _provider_counter_values(provider: ReportingProvider) -> dict[str, int]:
        protected_attempts = int(
            getattr(provider, "protected_http_attempts", provider.request_count)
        )
        token_refreshes = int(
            getattr(
                provider,
                "token_refresh_requests",
                getattr(provider, "oauth_request_count", 0),
            )
        )
        provider_retries = int(
            getattr(provider, "provider_retries", getattr(provider, "retry_count", 0))
        )
        return {
            "logical_download_operations": int(
                getattr(provider, "logical_download_operations", 0)
            ),
            "protected_http_attempts": protected_attempts,
            "token_refresh_requests": token_refreshes,
            "auth_refresh_replays": int(
                getattr(provider, "auth_refresh_replays", 0)
            ),
            "provider_retries": provider_retries,
            "validation_rejections": 0,
        }

    def _record_provider_counters(
        self,
        state: dict[str, Any],
        provider: ReportingProvider,
    ) -> None:
        counters = self._provider_counter_values(provider)
        state["request_count"] += provider.request_count
        state["retry_count"] += getattr(provider, "retry_count", 0)
        state["oauth_request_count"] = (
            state.get("oauth_request_count", 0)
            + getattr(provider, "oauth_request_count", 0)
        )
        for name, value in counters.items():
            if name == "validation_rejections":
                continue
            state[name] = int(state.get(name, 0)) + value

    def _load_state(self, reporting_job_id: str) -> tuple[Path, dict[str, Any]]:
        path = self._state_path(reporting_job_id)
        if not path.exists():
            raise ValueError("Reporting job was not found")
        state = read_json(path)
        has_separate_counters = "protected_http_attempts" in state
        state.setdefault("validation_rejection_count", 0)
        state.setdefault("logical_download_operations", 0)
        state.setdefault("protected_http_attempts", 0)
        state.setdefault("token_refresh_requests", 0)
        state.setdefault("auth_refresh_replays", 0)
        state.setdefault("provider_retries", 0)
        state.setdefault(
            "validation_rejections",
            int(state.get("validation_rejection_count", 0)),
        )
        state.setdefault("counter_history_complete", has_separate_counters)
        for report in state.get("reports", []):
            report.setdefault("validation_rejection_count", 0)
            report.setdefault("retry_available", report.get("status") != "DOWNLOADED")
        return path, state

    def _decode_and_validate_transport(self, download: ReportDownload) -> bytes:
        exact_bytes = download.exact_response_bytes
        encoding = self._content_encoding_classification(download.content_encoding)
        try:
            if encoding in {"IDENTITY", "NOT_PROVIDED"}:
                report_bytes = exact_bytes
            elif encoding == "GZIP":
                report_bytes = gzip.decompress(exact_bytes)
            elif encoding == "DEFLATE":
                try:
                    report_bytes = zlib.decompress(exact_bytes)
                except zlib.error:
                    report_bytes = zlib.decompress(exact_bytes, -zlib.MAX_WBITS)
            else:
                raise ReportValidationError(
                    "UNSUPPORTED_CONTENT_ENCODING",
                    "The official response uses an unsupported content encoding.",
                )
        except (gzip.BadGzipFile, EOFError, zlib.error) as error:
            raise ReportValidationError(
                "TRANSPORT_CONTENT_DECODING_FAILED",
                "The official response transport encoding could not be decoded.",
            ) from error

        content_type = self._safe_content_type(download.content_type)
        lowered = report_bytes.lstrip().lower()
        if content_type in {"application/json", "application/problem+json"}:
            raise ReportValidationError(
                "OFFICIAL_ERROR_PAYLOAD",
                "The official endpoint returned an error payload instead of a CSV report.",
            )
        if content_type == "text/html" or lowered.startswith(
            (b"<!doctype html", b"<html")
        ):
            raise ReportValidationError(
                "UNEXPECTED_HTML_RESPONSE",
                "The official endpoint returned HTML instead of a CSV report.",
            )
        if content_type not in {"NOT_PROVIDED", *ALLOWED_REPORT_CONTENT_TYPES}:
            raise ReportValidationError(
                "UNEXPECTED_CONTENT_TYPE",
                "The official response content type is not supported for CSV reports.",
            )
        if lowered.startswith((b"{", b"[")):
            raise ReportValidationError(
                "OFFICIAL_ERROR_PAYLOAD",
                "The official endpoint returned a structured payload instead of CSV.",
            )
        if b"\x00" in report_bytes[:4096]:
            raise ReportValidationError(
                "UNEXPECTED_BINARY_RESPONSE",
                "The official response contains unsupported binary content.",
            )
        return report_bytes

    def _preserve_rejected_report(
        self,
        state: dict[str, Any],
        report: dict[str, Any],
        download: ReportDownload,
    ) -> dict[str, Any]:
        exact_bytes = download.exact_response_bytes
        response_sha = hashlib.sha256(exact_bytes).hexdigest()
        attempt_number = int(report["validation_rejection_count"])
        attempted_at = self._timestamp()
        rejection_id = stable_id(
            "reporting_rejection",
            state["reporting_job_id"],
            report["remote_report_id"],
            str(attempt_number),
            response_sha,
        )
        target = (
            self.root
            / "reporting_rejections"
            / state["reporting_job_id"].replace(":", "_")
            / self._portable_id(report["remote_report_id"])
            / rejection_id.replace(":", "_")
        )
        if target.exists():
            return read_json(target / "rejection.json")
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=f".{target.name}.", dir=target.parent))
        quarantined_bytes = exact_bytes[:self.rejection_diagnostic_limit]
        record = {
            "schema_name": "youtube_reporting_rejection",
            "schema_version": "1.0.0",
            "rejection_id": rejection_id,
            "attempt_number": attempt_number,
            "connection_id": state["connection_id"],
            "studio_channel_id": state["studio_channel_id"],
            "reporting_job_id": state["reporting_job_id"],
            "remote_job_id": state["remote_job_id"],
            "remote_report_id": report["remote_report_id"],
            "attempted_at": attempted_at,
            "response_byte_size": len(exact_bytes),
            "response_sha256": response_sha,
            "safe_content_type": self._safe_content_type(download.content_type),
            "content_encoding_classification": self._content_encoding_classification(
                download.content_encoding
            ),
            "failure_code": report["failure_reason_code"],
            "failure_summary": report["failure_summary"],
            "retryable": True,
            "quarantine_filename": "official_response.bin",
            "quarantined_byte_size": len(quarantined_bytes),
            "truncated": len(quarantined_bytes) != len(exact_bytes),
            "diagnostic_limit_bytes": self.rejection_diagnostic_limit,
        }
        try:
            (temporary / "official_response.bin").write_bytes(quarantined_bytes)
            write_json(temporary / "rejection.json", record)
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
        return record

    @staticmethod
    def _safe_content_type(value: str | None) -> str:
        media_type = str(value or "").split(";", 1)[0].strip().lower()
        if not media_type:
            return "NOT_PROVIDED"
        if not re.fullmatch(r"[a-z0-9!#$&^_.+-]+/[a-z0-9!#$&^_.+-]+", media_type):
            return "INVALID"
        return media_type[:120]

    @staticmethod
    def _content_encoding_classification(value: str | None) -> str:
        encoding = str(value or "").split(",", 1)[0].strip().lower()
        if not encoding:
            return "NOT_PROVIDED"
        if encoding == "identity":
            return "IDENTITY"
        if encoding in {"gzip", "x-gzip"}:
            return "GZIP"
        if encoding == "deflate":
            return "DEFLATE"
        return "UNSUPPORTED"

    @staticmethod
    def _public_rejection(record: dict[str, Any]) -> dict[str, Any]:
        return {
            "rejection_id": record["rejection_id"],
            "attempt_number": record["attempt_number"],
            "attempted_at": record["attempted_at"],
            "response_byte_size": record["response_byte_size"],
            "response_sha256": record["response_sha256"],
            "safe_content_type": record["safe_content_type"],
            "content_encoding_classification": record[
                "content_encoding_classification"
            ],
            "failure_code": record["failure_code"],
            "failure_summary": record["failure_summary"],
            "retryable": record["retryable"],
            "truncated": record["truncated"],
            "quarantined_byte_size": record["quarantined_byte_size"],
        }

    @staticmethod
    def _failure_reason_code(
        error: Exception,
        *,
        before_body: bool = False,
    ) -> str:
        if isinstance(error, ReportValidationError):
            return error.code
        if isinstance(error, ReportingTransportError):
            return error.code
        if before_body:
            return "DOWNLOAD_FAILED_BEFORE_BODY"
        if isinstance(error, ProviderError):
            return "PROVIDER_DOWNLOAD_FAILED"
        return "DOWNLOAD_OR_PUBLICATION_FAILED"

    def _state_path(self, reporting_job_id: str) -> Path:
        return (
            self.root
            / "reporting_jobs"
            / reporting_job_id.replace(":", "_")
            / "state.json"
        )

    def _public_state(
        self,
        state: dict[str, Any],
        *,
        reused: bool = False,
    ) -> dict[str, Any]:
        reports = [{
            key: value
            for key, value in report.items()
            if key not in {"download_url", "failure_detail"}
        } for report in state["reports"]]
        return {
            "reporting_job_id": state["reporting_job_id"],
            "channel": {
                "studio_channel_id": state["studio_channel_id"],
                "display_name": self.data_manager._channel(
                    state["studio_channel_id"]
                )["channel"]["display_name"],
            },
            "report_type": state["report_type"],
            "status": state["status"],
            "requested_date_range": state["requested_date_range"],
            "remote_job_id": state["remote_job_id"],
            "remote_job_created_at": state.get("remote_job_created_at"),
            "reports": reports,
            "reports_available": len(reports),
            "reports_downloaded": len(state["dataset_ids"]),
            "dataset_ids": list(state["dataset_ids"]),
            "duplicate_reports_skipped": state["duplicate_reports_skipped"],
            "malformed_reports_rejected": state["malformed_reports_rejected"],
            "validation_rejection_count": state.get(
                "validation_rejection_count",
                0,
            ),
            "request_count": state["request_count"],
            "retry_count": state["retry_count"],
            "oauth_request_count": state.get("oauth_request_count", 0),
            "logical_download_operations": state.get(
                "logical_download_operations",
                0,
            ),
            "protected_http_attempts": state.get(
                "protected_http_attempts",
                0,
            ),
            "token_refresh_requests": state.get("token_refresh_requests", 0),
            "auth_refresh_replays": state.get("auth_refresh_replays", 0),
            "provider_retries": state.get("provider_retries", 0),
            "validation_rejections": state.get("validation_rejections", 0),
            "counter_history_complete": state.get(
                "counter_history_complete",
                False,
            ),
            "polling_stopped": state["polling_stopped"],
            "resumable": state["status"] == "PARTIAL",
            "created_at": state["created_at"],
            "updated_at": state["updated_at"],
            "remote_job_reused": reused,
            "failure_summary": state.get("failure_summary"),
            "next_action": self._next_action(state),
        }

    @staticmethod
    def _next_action(state: dict[str, Any]) -> str:
        if state["status"] in {"JOB_CREATED", "WAITING_FOR_REPORT"}:
            return "REFRESH_AVAILABILITY"
        if state["status"] in {"REPORT_AVAILABLE", "PARTIAL"}:
            return "RESUME_DOWNLOAD" if state["status"] == "PARTIAL" else "DOWNLOAD_REPORTS"
        return "VIEW_COVERAGE"

    @staticmethod
    def _validate_dates(start_date: str, end_date: str) -> None:
        start = datetime.strptime(start_date, "%Y-%m-%d").date()
        end = datetime.strptime(end_date, "%Y-%m-%d").date()
        if end < start:
            raise ValueError("end date must not precede start date")

    @staticmethod
    def _report_period_bounds(
        report: dict[str, Any],
    ) -> tuple[calendar_date, calendar_date]:
        values: list[datetime] = []
        for key in ("start_time", "end_time"):
            value = report.get(key)
            if not isinstance(value, str) or not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T"
                r"[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z",
                value,
            ):
                raise ReportValidationError(
                    "INVALID_REPORT_PERIOD",
                    "The official report period metadata is invalid.",
                )
            try:
                values.append(
                    datetime.fromisoformat(value[:-1] + "+00:00")
                )
            except ValueError as error:
                raise ReportValidationError(
                    "INVALID_REPORT_PERIOD",
                    "The official report period metadata is invalid.",
                ) from error
        start_timestamp, end_timestamp = values
        start_date = start_timestamp.date()
        end_date_exclusive = end_timestamp.date()
        if end_timestamp <= start_timestamp or end_date_exclusive <= start_date:
            raise ReportValidationError(
                "INVALID_REPORT_PERIOD",
                "The official report period metadata is invalid.",
            )
        return start_date, end_date_exclusive

    @staticmethod
    def _portable_id(value: str) -> str:
        safe = SAFE_ID.sub("_", value).strip("._")
        if not safe:
            raise ValueError("remote Reporting identity is not portable")
        return safe[:120]
