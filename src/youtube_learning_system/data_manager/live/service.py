from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ...common import canonical_json, stable_id, utc_iso
from ...storage import read_json, write_json
from ..contracts import CONTRACT_VERSION
from ..imports import csv_bytes, reject_secret_text
from ..service import DataManagerService, _freshness, _sha256, _write_bytes
from .oauth import OAuthService
from .provider import ProviderClient, ProviderError


LIVE_EXECUTION_SCHEMA = "owned_live_acquisition_execution/1.0.0"
LIVE_RECORD_SCHEMA = "owned_channel_live_metrics/1.0.0"
REPORTS: dict[str, tuple[str, str]] = {
    "daily_metrics": (
        "day,video",
        "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,"
        "likes,comments,shares,subscribersGained,subscribersLost,impressions,impressionsCtr",
    ),
    "traffic_sources": ("insightTrafficSourceType", "views,estimatedMinutesWatched"),
    "geography": ("country", "views,estimatedMinutesWatched"),
    "devices": ("deviceType", "views,estimatedMinutesWatched"),
    "subscriber_status": ("subscribedStatus", "views,estimatedMinutesWatched"),
}
RETENTION_METRICS = (
    "audienceWatchRatio,relativeRetentionPerformance,startedWatching,"
    "stoppedWatching,totalSegmentImpressions"
)


class CollectionBudgetExceeded(RuntimeError):
    pass


class LiveAcquisitionService:
    def __init__(
        self,
        data_manager: DataManagerService,
        oauth: OAuthService,
        provider_factory: Callable[[str], ProviderClient],
        now: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.data_manager = data_manager
        self.oauth = oauth
        self.provider_factory = provider_factory
        self.root = data_manager.root
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.sleep = sleep

    @property
    def discoveries_path(self) -> Path:
        return self.root / "registry" / "oauth_discoveries.json"

    def _timestamp(self) -> str:
        return utc_iso(self.now())

    def _discoveries(self) -> dict[str, Any]:
        if not self.discoveries_path.exists():
            return {"schema_name": "oauth_discovered_channels", "schema_version": "1.0.0", "connections": {}}
        return read_json(self.discoveries_path)

    def discover_channels(self, connection_id: str, request_budget: int = 20) -> dict[str, Any]:
        provider = self.provider_factory(connection_id)
        state = {
            "items": [],
            "next_page_token": None,
            "request_count": 0,
            "request_budget": request_budget,
            "retry_count": 0,
        }
        while True:
            payload = self._call(
                state,
                lambda token=state["next_page_token"]: provider.list_channels(token),
            )
            state["items"].extend(payload.get("items", []))
            state["next_page_token"] = payload.get("nextPageToken")
            if not state["next_page_token"]:
                break
        safe_items = [self._safe_channel(item) for item in state["items"]]
        records = self._discoveries()
        records["connections"][connection_id] = {
            "connection_id": connection_id,
            "discovered_at": self._timestamp(),
            "channels": safe_items,
        }
        write_json(self.discoveries_path, records)
        connections = self.oauth._connections()
        for connection in connections["connections"]:
            if connection["connection_id"] == connection_id:
                connection["last_validated_at"] = self._timestamp()
                connection["discovered_channels"] = [
                    item["channel_id"] for item in safe_items
                ]
                write_json(self.oauth.connections_path, connections)
                break
        return {
            "connection_id": connection_id,
            "channels": safe_items,
            "request_count": state["request_count"],
        }

    @staticmethod
    def _safe_channel(item: dict[str, Any]) -> dict[str, Any]:
        snippet = item.get("snippet") or {}
        content = item.get("contentDetails") or {}
        related = content.get("relatedPlaylists") or {}
        thumbnails = snippet.get("thumbnails") or {}
        thumbnail = next(iter(thumbnails.values()), {}) if thumbnails else {}
        safe_text = {
            "display_name": str(snippet.get("title", "Unnamed channel")),
            "description": str(snippet.get("description", "")),
            "thumbnail_url": str(thumbnail.get("url", "")),
            "uploads_playlist_id": str(related.get("uploads", "")),
        }
        for value in safe_text.values():
            reject_secret_text(value)
        return {
            "channel_id": str(item.get("id", "")),
            **safe_text,
            "statistics": item.get("statistics") or {},
            "status": item.get("status") or {},
        }

    def register_discovered_channels(
        self,
        connection_id: str,
        channel_ids: list[str],
    ) -> list[dict[str, Any]]:
        discoveries = self._discoveries().get("connections", {}).get(connection_id)
        if not discoveries:
            raise ValueError("discover authorized channels before registering them")
        by_id = {item["channel_id"]: item for item in discoveries["channels"]}
        if not channel_ids or any(channel_id not in by_id for channel_id in channel_ids):
            raise ValueError("selected channel was not returned by the authorized account")
        registry = self.data_manager._registry()
        results = []
        live_connection = self.oauth.connection(connection_id)
        for channel_id in sorted(set(channel_ids)):
            discovered = by_id[channel_id]
            existing = None
            for record in registry["channels"]:
                if record["channel"]["external_youtube_channel_id"] == channel_id:
                    existing = record
                    break
            if existing is None:
                existing = self.data_manager.register_channel(
                    discovered["display_name"],
                    channel_id,
                    None,
                    None,
                )
                registry = self.data_manager._registry()
                existing = next(
                    item for item in registry["channels"]
                    if item["channel"]["external_youtube_channel_id"] == channel_id
                )
            elif existing["channel"]["external_youtube_channel_id"] != channel_id:
                raise ValueError("authorized channel identity mismatch")
            live_connection_id = stable_id("authorized_connection", connection_id, channel_id)
            authorized = self.data_manager.contracts.validate("data_connection_reference", {
                "schema_name": "data_connection_reference",
                "schema_version": CONTRACT_VERSION,
                "connection_id": live_connection_id,
                "connection_type": "OWNED_AUTHORIZED",
                "studio_channel_ids": [existing["channel"]["studio_channel_id"]],
                "authorized_account_scope": connection_id,
                "authorization_classification": "READ_ONLY_AUTHORIZED",
                "status": "ACTIVE",
                "created_at": existing["channel"]["created_at"],
                "validated_at": self._timestamp(),
                "revoked_at": None,
            })
            existing["live_connection"] = authorized
            existing["live_connection_id"] = live_connection_id
            existing["authorized_account_display_name"] = live_connection.get("account_display_name")
            results.append(existing)
            write_json(self.data_manager.registry_path, registry)
        write_json(self.data_manager.registry_path, registry)
        return results

    def estimate(
        self,
        connection_id: str,
        channel_ids: list[str],
        categories: list[str],
        retention_video_limit: int = 0,
    ) -> dict[str, Any]:
        discoveries = self._discoveries().get("connections", {}).get(connection_id, {})
        by_id = {item["channel_id"]: item for item in discoveries.get("channels", [])}
        unknown = [item for item in channel_ids if item not in by_id]
        if unknown:
            raise ValueError("estimate requires discovered channels")
        channel_count = len(set(channel_ids))
        video_estimate = sum(
            int((by_id[item].get("statistics") or {}).get("videoCount", 0))
            for item in set(channel_ids)
        )
        report_count = sum(1 for category in categories if category in REPORTS)
        requests = channel_count + channel_count + ((video_estimate + 49) // 50)
        requests += report_count * channel_count
        requests += retention_video_limit * channel_count if "retention" in categories else 0
        return {
            "channel_count": channel_count,
            "estimated_video_count": video_estimate,
            "requested_categories": categories,
            "estimated_requests_lower_bound": requests,
            "retention_video_limit": retention_video_limit,
        }

    def collect(
        self,
        connection_id: str,
        studio_channel_id: str,
        start_date: str,
        end_date: str,
        categories: list[str],
        request_budget: int,
        mode: str = "FULL",
        parent_dataset_id: str | None = None,
        retention_video_limit: int = 0,
        resume_job_id: str | None = None,
    ) -> dict[str, Any]:
        if mode not in {"FULL", "INCREMENTAL"}:
            raise ValueError("collection mode must be FULL or INCREMENTAL")
        if start_date > end_date:
            raise ValueError("start date must not be after end date")
        if request_budget < 1 or request_budget > 10000:
            raise ValueError("request budget must be between 1 and 10000")
        allowed = set(REPORTS) | {"retention"}
        if not categories or any(category not in allowed for category in categories):
            raise ValueError("unsupported live collection category")
        channel = self.data_manager._channel(studio_channel_id)
        if channel.get("live_connection_id") is None:
            raise ValueError("selected channel is not bound to the authorized connection")
        if channel["live_connection"]["authorized_account_scope"] != connection_id:
            raise ValueError("authorized connection does not match selected channel")
        parent_dataset_id = parent_dataset_id or (
            self.data_manager.list_datasets(studio_channel_id)[0]["dataset_id"]
            if mode == "INCREMENTAL" and self.data_manager.list_datasets(studio_channel_id)
            else None
        )
        if mode == "INCREMENTAL" and not parent_dataset_id:
            raise ValueError("incremental collection requires a parent dataset")
        if mode == "INCREMENTAL" and parent_dataset_id:
            parent = self.data_manager.dataset_detail(parent_dataset_id)["manifest"]
            if parent["data_access_classification"] != "OWNED_AUTHORIZED":
                raise ValueError("incremental live collection requires an authorized parent dataset")
        job_id = resume_job_id or stable_id(
            "live_collection_job",
            connection_id,
            studio_channel_id,
            start_date,
            end_date,
            ",".join(sorted(set(categories))),
            mode,
            parent_dataset_id or "",
        )
        job_dir = self.root / "live_jobs" / job_id.replace(":", "_")
        state_path = job_dir / "checkpoint.json"
        state = read_json(state_path) if state_path.exists() else self._new_state(
            job_id, connection_id, studio_channel_id, start_date, end_date,
            categories, request_budget, mode, parent_dataset_id, retention_video_limit,
        )
        if state.get("published_dataset_id"):
            return self._job_result(
                state,
                self.data_manager.dataset_detail(state["published_dataset_id"])["manifest"],
            )
        state["request_budget"] = request_budget
        if resume_job_id:
            for report in state["reports"].values():
                if report.get("status") == "FAILED":
                    report["status"] = "RUNNING"
        try:
            self._run(state, state_path)
        except CollectionBudgetExceeded:
            state["status"] = "PARTIAL"
            state["recovery_state"] = "REQUEST_BUDGET_EXHAUSTED"
            self._persist_state(state_path, state)
            return self._job_result(state, None)
        result = self._publish(state, state_path)
        return self._job_result(state, result)

    def job_status(self, job_id: str) -> dict[str, Any]:
        path = self.root / "live_jobs" / job_id.replace(":", "_") / "checkpoint.json"
        if not path.exists():
            raise ValueError("live collection job was not found")
        state = read_json(path)
        return {
            "job_id": state["job_id"],
            "status": state["status"],
            "recovery_state": state.get("recovery_state"),
            "request_count": state["request_count"],
            "request_budget": state["request_budget"],
            "retry_count": state["retry_count"],
            "catalog_video_count": len(state["catalog"].get("videos", [])),
            "catalog_page_complete": state["catalog"].get("playlist_complete", False),
            "reports": {
                key: {"status": value.get("status"), "row_count": len(value.get("rows", []))}
                for key, value in state["reports"].items()
            },
            "failures": state["failures"],
        }

    def _new_state(
        self, job_id: str, connection_id: str, studio_channel_id: str,
        start_date: str, end_date: str, categories: list[str],
        request_budget: int, mode: str, parent_dataset_id: str | None,
        retention_video_limit: int,
    ) -> dict[str, Any]:
        return {
            "job_id": job_id,
            "connection_id": connection_id,
            "studio_channel_id": studio_channel_id,
            "start_date": start_date,
            "end_date": end_date,
            "categories": sorted(set(categories)),
            "request_budget": request_budget,
            "request_count": 0,
            "retry_count": 0,
            "mode": mode,
            "parent_dataset_id": parent_dataset_id,
            "retention_video_limit": retention_video_limit,
            "status": "RUNNING",
            "created_at": self._timestamp(),
            "catalog": {
                "channel": None,
                "playlist_items": [],
                "playlist_next_token": None,
                "playlist_complete": False,
                "videos": [],
                "video_index": 0,
            },
            "reports": {},
            "warnings": [],
            "failures": [],
        }

    def _run(self, state: dict[str, Any], state_path: Path) -> None:
        provider = self.provider_factory(state["connection_id"])
        catalog = state["catalog"]
        if catalog["channel"] is None:
            payload = self._call(state, lambda: provider.channel_details(
                self.data_manager._channel(state["studio_channel_id"])["channel"]["external_youtube_channel_id"]
            ))
            items = payload.get("items", [])
            if not items:
                raise ValueError("authorized channel metadata was empty")
            catalog["channel"] = items[0]
            self._persist_state(state_path, state)
        uploads = ((catalog["channel"].get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")
        if not uploads:
            raise ValueError("authorized channel has no uploads playlist")
        while not catalog["playlist_complete"]:
            payload = self._call(state, lambda token=catalog["playlist_next_token"]: provider.list_uploads(uploads, token))
            catalog["playlist_items"].extend(payload.get("items", []))
            catalog["playlist_next_token"] = payload.get("nextPageToken")
            catalog["playlist_complete"] = not bool(catalog["playlist_next_token"])
            self._persist_state(state_path, state)
        video_ids = sorted({
            str(((item.get("contentDetails") or {}).get("videoId")) or "")
            for item in catalog["playlist_items"]
            if ((item.get("contentDetails") or {}).get("videoId"))
        })
        while catalog["video_index"] < len(video_ids):
            batch = video_ids[catalog["video_index"]:catalog["video_index"] + 50]
            payload = self._call(state, lambda batch=batch: provider.video_details(batch))
            catalog["videos"].extend(payload.get("items", []))
            catalog["video_index"] += len(batch)
            self._persist_state(state_path, state)
        for category in state["categories"]:
            if category == "retention":
                self._collect_retention(state, state_path, provider)
            else:
                self._collect_report(state, state_path, provider, category)
        state["status"] = "PARTIAL" if state["failures"] else "COMPLETED"
        state["completed_at"] = self._timestamp()
        self._persist_state(state_path, state)

    def _collect_report(
        self, state: dict[str, Any], state_path: Path,
        provider: ProviderClient, category: str,
    ) -> None:
        report = state["reports"].setdefault(category, {
            "status": "RUNNING", "rows": [], "next_page_token": None,
        })
        dimensions, metrics = REPORTS[category]
        while report["status"] == "RUNNING":
            params = {
                "ids": f"channel=={self.data_manager._channel(state['studio_channel_id'])['channel']['external_youtube_channel_id']}",
                "startDate": state["start_date"],
                "endDate": state["end_date"],
                "dimensions": dimensions,
                "metrics": metrics,
                "maxResults": "200",
            }
            if report["next_page_token"]:
                params["pageToken"] = report["next_page_token"]
            try:
                payload = self._call(state, lambda params=params: provider.analytics_report(params))
            except ProviderError as error:
                self._report_failure(state, report, category, error)
                self._persist_state(state_path, state)
                return
            report["rows"].extend(self._response_rows(payload))
            report["next_page_token"] = payload.get("nextPageToken")
            if not report["next_page_token"]:
                report["status"] = "COMPLETED"
            self._persist_state(state_path, state)

    def _collect_retention(
        self, state: dict[str, Any], state_path: Path,
        provider: ProviderClient,
    ) -> None:
        videos = [
            str(item.get("id"))
            for item in state["catalog"]["videos"]
            if item.get("id")
        ][: max(0, state["retention_video_limit"])]
        for video_id in videos:
            key = f"retention:{video_id}"
            report = state["reports"].setdefault(key, {"status": "RUNNING", "rows": []})
            report["video_id"] = video_id
            if report["status"] != "RUNNING":
                continue
            params = {
                "ids": f"channel=={self.data_manager._channel(state['studio_channel_id'])['channel']['external_youtube_channel_id']}",
                "startDate": state["start_date"],
                "endDate": state["end_date"],
                "dimensions": "elapsedVideoTimeRatio",
                "metrics": RETENTION_METRICS,
                "filters": f"video=={video_id}",
                "maxResults": "100",
            }
            try:
                payload = self._call(state, lambda params=params: provider.analytics_report(params))
            except ProviderError as error:
                self._report_failure(state, report, key, error)
                self._persist_state(state_path, state)
                continue
            rows = self._response_rows(payload)
            report["rows"] = rows
            if rows:
                report["status"] = "COMPLETED"
                report.pop("reason_code", None)
            else:
                report["status"] = "UNAVAILABLE"
                report["reason_code"] = "EMPTY_OFFICIAL_RESPONSE"
                self._record_failure(state, "retention")
                state["warnings"].append(
                    f"retention video {video_id} returned no official rows."
                )
            self._persist_state(state_path, state)

    def _call(self, state: dict[str, Any], function: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        if state["request_count"] >= state["request_budget"]:
            raise CollectionBudgetExceeded("request budget exhausted")
        attempt = 0
        while True:
            state["request_count"] += 1
            try:
                return function()
            except ProviderError as error:
                if not error.retryable or attempt >= 2:
                    raise
                attempt += 1
                state["retry_count"] += 1
                self.sleep(2 ** (attempt - 1))
                if state["request_count"] >= state["request_budget"]:
                    raise CollectionBudgetExceeded("request budget exhausted")

    @staticmethod
    def _response_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
        headers = [str(item.get("name")) for item in payload.get("columnHeaders", [])]
        return [
            dict(zip(headers, row))
            for row in payload.get("rows", [])
        ]

    @staticmethod
    def _report_failure(
        state: dict[str, Any], report: dict[str, Any], category: str, error: ProviderError,
    ) -> None:
        report["status"] = "UNSUPPORTED" if error.unsupported else "FAILED"
        report["reason_code"] = (
            "UNSUPPORTED_OFFICIAL_REPORT"
            if error.unsupported
            else "BOUNDED_RETRIES_EXHAUSTED"
        )
        report["error"] = "unsupported_or_unavailable"
        state["warnings"].append(f"{category} was unavailable or unsupported.")
        LiveAcquisitionService._record_failure(
            state,
            "retention" if category.startswith("retention:") else category,
        )

    @staticmethod
    def _record_failure(state: dict[str, Any], category: str) -> None:
        if category not in state["failures"]:
            state["failures"].append(category)

    @staticmethod
    def _retention_summary(state: dict[str, Any]) -> dict[str, Any]:
        reports = [
            report for key, report in state["reports"].items()
            if key.startswith("retention:")
        ]
        counts = {
            "attempted": len(reports),
            "collected": sum(report.get("status") == "COMPLETED" for report in reports),
            "unavailable": sum(report.get("status") == "UNAVAILABLE" for report in reports),
            "unsupported": sum(report.get("status") == "UNSUPPORTED" for report in reports),
            "failed": sum(report.get("status") == "FAILED" for report in reports),
        }
        if not reports:
            status = "NOT_REQUESTED"
        elif counts["collected"] == len(reports):
            status = "COMPLETED"
        elif counts["unsupported"] == len(reports):
            status = "UNSUPPORTED"
        elif counts["unavailable"] == len(reports):
            status = "UNAVAILABLE"
        elif counts["failed"] and not counts["collected"]:
            status = "FAILED"
        else:
            status = "PARTIAL"
        return {"status": status, "counts": counts, "reports": reports}

    @staticmethod
    def _retention_summary_text(summary: dict[str, Any]) -> str:
        counts = summary["counts"]
        video_ids = [
            str(report.get("video_id"))
            for report in summary["reports"]
            if report.get("video_id")
        ]
        suffix = f"; video_ids={','.join(video_ids)}" if video_ids else ""
        return (
            "retention attempts: "
            f"attempted={counts['attempted']}; "
            f"collected={counts['collected']}; "
            f"unavailable={counts['unavailable']}; "
            f"unsupported={counts['unsupported']}; "
            f"failed={counts['failed']}"
            f"{suffix}"
        )

    @staticmethod
    def _retention_reason(report: dict[str, Any]) -> str:
        reason = str(report.get("reason_code") or "NOT_RETURNED")
        video_id = report.get("video_id")
        return f"{reason} (video_id={video_id})" if video_id else reason

    @staticmethod
    def _persist_state(path: Path, state: dict[str, Any]) -> None:
        write_json(path, state)

    def _publish(self, state: dict[str, Any], state_path: Path) -> dict[str, Any]:
        canonical_dataset_id = stable_id(
            "live_dataset",
            state["job_id"],
            _sha256(canonical_json(state).encode("utf-8")),
        )
        dataset_dir = self.root / "datasets" / canonical_dataset_id.replace(":", "_")
        manifest_path = dataset_dir / "dataset_manifest.json"
        if manifest_path.exists():
            return read_json(manifest_path)
        channel = self.data_manager._channel(state["studio_channel_id"])
        timestamp = self._timestamp()
        normalized = self._normalized_files(state)
        content_sha = _sha256(b"".join(normalized.values()))
        status_by_category = {
            category: state["reports"].get(category, {}).get("status", "UNAVAILABLE")
            for category in state["categories"]
            if category in REPORTS
        }
        if "retention" in state["categories"]:
            retention_summary = self._retention_summary(state)
            status_by_category["retention"] = retention_summary["status"]
        else:
            retention_summary = None
        collected = [category for category, status in status_by_category.items() if status == "COMPLETED"]
        unsupported = [category for category, status in status_by_category.items() if status == "UNSUPPORTED"]
        unavailable = [
            category for category, status in status_by_category.items()
            if status in {"FAILED", "NOT_REQUESTED", "PARTIAL", "UNAVAILABLE"} and category not in unsupported
        ]
        partial_collections = [
            {
                "category": category,
                "reason": (
                    self._retention_summary_text(retention_summary)
                    if category == "retention" and retention_summary
                    else "The official report was unavailable or failed after bounded retries."
                ),
            }
            for category, status in status_by_category.items()
            if status in {"FAILED", "PARTIAL"}
        ]
        warnings = list(state["warnings"])
        if retention_summary is not None:
            warnings.append(self._retention_summary_text(retention_summary))
        coverage = self.data_manager.contracts.validate("coverage_report", {
            "schema_name": "coverage_report",
            "schema_version": CONTRACT_VERSION,
            "coverage_report_id": stable_id("coverage", state["job_id"]),
            "dataset_id": canonical_dataset_id,
            "data_access_classification": "OWNED_AUTHORIZED",
            "requested_data_categories": state["categories"],
            "collected_data_categories": collected,
            "unavailable_data_categories": unavailable,
            "unsupported_data_categories": unsupported,
            "permission_failures": [],
            "partial_collections": partial_collections,
            "channel_coverage": [{
                "studio_channel_id": state["studio_channel_id"],
                "video_count": len(state["catalog"]["videos"]),
                "date_range": {"start_date": state["start_date"], "end_date": state["end_date"]},
                "row_count": len(self._daily_rows(state)),
            }],
            "row_count": len(self._daily_rows(state)),
            "freshness_status": _freshness(state["end_date"], self.now()),
            "metric_availability": [
                {"category": category, "status": "COLLECTED" if category in collected else "UNSUPPORTED" if category in unsupported else "UNAVAILABLE", "zero_value_count": 0}
                for category in state["categories"]
            ],
            "warnings": warnings,
            "collection_errors": [],
            "created_at": timestamp,
        })
        dataset_id = canonical_dataset_id
        job = self.data_manager.contracts.validate("collection_job_record", {
            "schema_name": "collection_job_record",
            "schema_version": CONTRACT_VERSION,
            "collection_job_id": state["job_id"],
            "owner_system": "learning-system",
            "connection_ids": [channel["live_connection_id"]],
            "selected_studio_channel_ids": [state["studio_channel_id"]],
            "cohort_id": None,
            "requested_date_range": {"start_date": state["start_date"], "end_date": state["end_date"]},
            "requested_data_categories": state["categories"],
            "collection_mode": state["mode"],
            "include_comments": False,
            "lifecycle_status": "PARTIAL" if state["status"] == "PARTIAL" else "COMPLETED",
            "created_at": state["created_at"],
            "started_at": state["created_at"],
            "completed_at": timestamp,
            "checkpoint_reference": str(state_path.relative_to(self.root).as_posix()),
            "quota_report": {
                "status": "WITHIN_LIMIT",
                "units_requested": state["request_budget"],
                "units_consumed": state["request_count"],
                "partial_result": bool(state["failures"]),
            },
            "failure_summary": "; ".join(state["failures"]) if state["failures"] else None,
            "result_dataset_ids": [dataset_id],
        })
        manifest = self.data_manager.contracts.validate("dataset_manifest", {
            "schema_name": "dataset_manifest",
            "schema_version": CONTRACT_VERSION,
            "dataset_id": dataset_id,
            "producing_system": "learning-system",
            "dataset_type": "OWNED_CHANNEL_DATASET",
            "included_channels": [{"studio_channel_id": state["studio_channel_id"], "channel_classification": "OWNED_CHANNEL"}],
            "source_classifications": ["OWNED_AUTHORIZED"],
            "data_access_classification": "OWNED_AUTHORIZED",
            "data_categories": collected or ["catalog"],
            "collection_period": {"start_date": state["start_date"], "end_date": state["end_date"]},
            "collected_at": timestamp,
            "data_date_range": {"start_date": state["start_date"], "end_date": state["end_date"]},
            "record_schema_id": LIVE_RECORD_SCHEMA,
            "file_count": len(normalized),
            "row_count": len(self._daily_rows(state)),
            "completeness_status": "PARTIAL" if unavailable or unsupported or state["failures"] else "COMPLETE",
            "freshness_status": coverage["freshness_status"],
            "missing_data": self._missing_manifest_entries(
                state, unsupported, unavailable,
            ),
            "collection_job_ids": [state["job_id"]],
            "content_sha256": content_sha,
            "integrity_status": "VERIFIED",
            "data_status": "ACTIVE",
            "parent_dataset_id": state["parent_dataset_id"],
        })
        execution = {
            "schema_name": LIVE_EXECUTION_SCHEMA,
            "schema_version": "1.0.0",
            "source_classification": "OWNED_AUTHORIZED",
            "connection_id": channel["live_connection_id"],
            "oauth_connection_id": state["connection_id"],
            "request_count": state["request_count"],
            "retry_count": state["retry_count"],
            "request_budget": state["request_budget"],
            "requested_categories": state["categories"],
            "collected_categories": collected,
            "unavailable_categories": unavailable,
            "unsupported_categories": unsupported,
            "created_at": timestamp,
            "credential_material_exported": False,
            "provider": "youtube_data_api_v3_and_youtube_analytics_targeted_queries",
        }
        source_summary = {
            "schema_name": "owned_live_source_request_summary",
            "schema_version": "1.0.0",
            "api_classification": "OFFICIAL_GOOGLE_YOUTUBE_APIS",
            "data_api": "YouTube Data API v3",
            "analytics_api": "YouTube Analytics API targeted reports",
            "request_count": state["request_count"],
            "retry_count": state["retry_count"],
            "categories": state["categories"],
            "created_at": timestamp,
        }
        source_descriptor = self.data_manager.contracts.validate("portable_file_descriptor", {
            "schema_name": "portable_file_descriptor",
            "schema_version": CONTRACT_VERSION,
            "role": "DATA",
            "storage_location": "source/source_request_summary.json",
            "media_type": "application/json",
            "file_format": "JSON",
            "byte_size": len(canonical_json(source_summary).encode("utf-8")),
            "checksum": _sha256(canonical_json(source_summary).encode("utf-8")),
            "row_count": None,
            "studio_channel_ids": [state["studio_channel_id"]],
            "dataset_ids": [dataset_id],
            "data_access_classification": "OWNED_AUTHORIZED",
            "data_origin_classification": "OWNED_AUTHORIZED_DATA",
            "evidence_status": "UNVERIFIED",
            "approval_status": "NOT_REQUIRED",
            "automatic_research_writeback": False,
            "compression": None,
        })
        dataset_dir.parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=f".{dataset_dir.name}.", dir=dataset_dir.parent))
        try:
            (temporary / "normalized").mkdir(parents=True)
            (temporary / "source").mkdir()
            for name, payload in normalized.items():
                _write_bytes(temporary / "normalized" / name, payload)
            write_json(temporary / "collection_job.json", job)
            write_json(temporary / "coverage_report.json", coverage)
            write_json(temporary / "live_execution.json", execution)
            write_json(temporary / "source" / "source_request_summary.json", source_summary)
            write_json(temporary / "source_descriptor.json", source_descriptor)
            write_json(temporary / "dataset_manifest.json", manifest)
            os.replace(temporary, dataset_dir)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
        state["published_dataset_id"] = dataset_id
        self._persist_state(state_path, state)
        return manifest

    def _normalized_files(self, state: dict[str, Any]) -> dict[str, bytes]:
        files = {
            "videos.csv": self._videos_csv(state),
            "daily_metrics.csv": self._report_csv(state, "daily_metrics"),
            "missing_data.csv": self._missing_csv(state),
        }
        for category in ("traffic_sources", "geography", "devices", "subscriber_status"):
            if state["reports"].get(category, {}).get("status") == "COMPLETED":
                files[f"{category}.csv"] = self._report_csv(state, category)
        retention = [
            (key, value) for key, value in state["reports"].items()
            if key.startswith("retention:")
        ]
        for key, value in retention:
            files[f"retention/{key.split(':', 1)[1]}.csv"] = self._retention_csv(value)
        return files

    def _videos_csv(self, state: dict[str, Any]) -> bytes:
        rows = []
        external_id = self.data_manager._channel(state["studio_channel_id"])["channel"]["external_youtube_channel_id"]
        for item in sorted(state["catalog"]["videos"], key=lambda item: str(item.get("id", ""))):
            snippet = item.get("snippet") or {}
            details = item.get("contentDetails") or {}
            status = item.get("status") or {}
            thumbnails = snippet.get("thumbnails") or {}
            thumbnail = next(iter(thumbnails.values()), {}) if thumbnails else {}
            rows.append({
                "studio_channel_id": state["studio_channel_id"],
                "youtube_channel_id": external_id,
                "video_id": item.get("id", ""),
                "title": snippet.get("title", ""),
                "description": snippet.get("description", ""),
                "published_at": snippet.get("publishedAt", ""),
                "duration": details.get("duration", ""),
                "category_id": snippet.get("categoryId", ""),
                "privacy_status": status.get("privacyStatus", ""),
                "thumbnail_url": thumbnail.get("url", ""),
                "uploads_playlist_id": ((state["catalog"]["channel"].get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads", ""),
                "collected_at": state["created_at"],
            })
        columns = ["studio_channel_id", "youtube_channel_id", "video_id", "title", "description", "published_at", "duration", "category_id", "privacy_status", "thumbnail_url", "uploads_playlist_id", "collected_at"]
        return csv_bytes(tuple(rows), columns)

    def _daily_rows(self, state: dict[str, Any]) -> list[dict[str, Any]]:
        return state["reports"].get("daily_metrics", {}).get("rows", [])

    def _report_csv(self, state: dict[str, Any], category: str) -> bytes:
        return self._rows_csv(state["reports"].get(category, {}).get("rows", []))

    @staticmethod
    def _rows_csv(rows: list[dict[str, Any]]) -> bytes:
        if not rows:
            return b"row_status\nUNAVAILABLE\n"
        columns = sorted({key for row in rows for key in row})
        stream = io.StringIO(newline="")
        writer = csv.DictWriter(stream, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows({key: row.get(key, "") for key in columns} for row in rows)
        return stream.getvalue().encode("utf-8")

    @classmethod
    def _retention_csv(cls, report: dict[str, Any]) -> bytes:
        rows = report.get("rows", [])
        if rows:
            return cls._rows_csv(rows)
        status = report.get("status", "UNAVAILABLE")
        return f"row_status\n{status}\n".encode("utf-8")

    def _missing_csv(self, state: dict[str, Any]) -> bytes:
        rows = []
        for category, report in state["reports"].items():
            if report.get("status") != "COMPLETED":
                rows.append({
                    "category": "retention" if category.startswith("retention:") else category,
                    "status": "UNSUPPORTED" if report.get("status") == "UNSUPPORTED" else "UNAVAILABLE",
                    "video_id": report.get("video_id", ""),
                    "reason": self._retention_reason(report) if category.startswith("retention:") else "Not returned by the authorized official report.",
                })
        return csv_bytes(tuple(rows), ["category", "status", "video_id", "reason"]) if rows else b"category,status,video_id,reason\n"

    def _missing_manifest_entries(
        self,
        state: dict[str, Any],
        unsupported: list[str],
        unavailable: list[str],
    ) -> list[dict[str, str]]:
        entries = []
        if "retention" in unsupported or "retention" in unavailable:
            summary = self._retention_summary(state)
            for report in summary["reports"]:
                if report.get("status") != "COMPLETED":
                    entries.append({
                        "category": "retention",
                        "status": "UNSUPPORTED" if report.get("status") == "UNSUPPORTED" else "UNAVAILABLE",
                        "reason": self._retention_reason(report),
                    })
            if not summary["reports"]:
                entries.append({
                    "category": "retention",
                    "status": "UNAVAILABLE",
                    "reason": "NOT_REQUESTED (no eligible videos selected)",
                })
        for category in unsupported + unavailable:
            if category == "retention":
                continue
            entries.append({
                "category": category,
                "status": "UNSUPPORTED" if category in unsupported else "UNAVAILABLE",
                "reason": "Not returned by the authorized official report.",
            })
        return entries

    @staticmethod
    def _job_result(state: dict[str, Any], manifest: dict[str, Any] | None) -> dict[str, Any]:
        return {
            "job_id": state["job_id"],
            "status": state["status"],
            "recovery_state": state.get("recovery_state"),
            "request_count": state["request_count"],
            "retry_count": state["retry_count"],
            "request_budget": state["request_budget"],
            "dataset": manifest,
            "failures": state["failures"],
        }
