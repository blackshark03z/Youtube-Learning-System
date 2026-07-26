from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import shutil
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..common import canonical_json, stable_id, utc_iso
from ..storage import read_json, write_json
from .contracts import CONTRACT_VERSION, SharedContractRegistry
from .imports import (
    METRIC_COLUMNS,
    NORMALIZED_COLUMNS,
    ParsedImport,
    csv_bytes,
    parse_import,
    reject_secret_text,
)


DEFAULT_RUNTIME_ROOT = Path(r"D:\Youtube\_runtime\learning-system\data_manager")
IMPORT_RECORD_SCHEMA = "owned_manual_import_execution/1.0.0"
EXPORT_REVISION = "reporting-bulk-v1"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _freshness(end_date: str, today: datetime) -> str:
    age = (today.date() - datetime.fromisoformat(end_date).date()).days
    if age < 0:
        return "UNKNOWN"
    if age <= 30:
        return "CURRENT"
    if age <= 90:
        return "STALE"
    return "EXPIRED"


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def portable_row_count(name: str, data: bytes) -> int | None:
    suffix = Path(name).suffix.casefold()
    if suffix == ".csv":
        try:
            stream = io.StringIO(data.decode("utf-8-sig"), newline="")
            reader = csv.reader(stream, strict=True)
            header = next(reader, None)
            if header is None:
                return 0
            count = 0
            for row in reader:
                if not row:
                    continue
                if len(row) != len(header):
                    raise ValueError(
                        f"CSV row has {len(row)} fields; expected {len(header)}"
                    )
                count += 1
            return count
        except (UnicodeDecodeError, csv.Error, ValueError) as error:
            raise ValueError(f"malformed CSV export member: {name}") from error
    if suffix == ".jsonl":
        try:
            count = 0
            for line in data.decode("utf-8-sig").splitlines():
                if not line.strip():
                    continue
                if not isinstance(json.loads(line), dict):
                    raise ValueError("JSONL records must be objects")
                count += 1
            return count
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
            raise ValueError(f"malformed JSONL export member: {name}") from error
    return None


class DataManagerService:
    def __init__(
        self,
        runtime_root: Path | str | None = None,
        now: Callable[[], datetime] | None = None,
        contracts: SharedContractRegistry | None = None,
    ):
        configured = runtime_root or os.environ.get("LEARNING_DATA_RUNTIME_ROOT")
        self.root = Path(configured).resolve() if configured else DEFAULT_RUNTIME_ROOT
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.contracts = contracts or SharedContractRegistry()

    @property
    def registry_path(self) -> Path:
        return self.root / "registry" / "channels.json"

    def _timestamp(self) -> str:
        return utc_iso(self.now())

    def _registry(self) -> dict[str, Any]:
        if not self.registry_path.exists():
            return {"schema_name": "owned_channel_registry", "schema_version": "1.0.0", "channels": []}
        return read_json(self.registry_path)

    def list_channels(self) -> list[dict[str, Any]]:
        return sorted(self._registry()["channels"], key=lambda item: item["channel"]["display_name"].casefold())

    def register_channel(
        self,
        display_name: str,
        external_youtube_channel_id: str | None = None,
        market: str | None = None,
        language: str | None = None,
    ) -> dict[str, Any]:
        display_name = display_name.strip()
        external_id = (external_youtube_channel_id or "").strip() or None
        if not display_name:
            raise ValueError("display name is required")
        for value in (display_name, external_id, market, language):
            if value:
                reject_secret_text(value)
        if external_id and (
            len(external_id) > 128
            or not all(character.isalnum() or character in "_-" for character in external_id)
        ):
            raise ValueError("YouTube channel ID contains unsupported characters")
        identity = external_id or display_name.casefold()
        studio_channel_id = stable_id("owned_channel", identity)
        registry = self._registry()
        for record in registry["channels"]:
            channel = record["channel"]
            if channel["studio_channel_id"] == studio_channel_id:
                if channel["display_name"] != display_name or channel["external_youtube_channel_id"] != external_id:
                    raise ValueError("owned channel identity collision")
                return record
            if external_id and channel["external_youtube_channel_id"] == external_id:
                raise ValueError("YouTube channel ID is already registered")
        timestamp = self._timestamp()
        channel = self.contracts.validate("shared_channel_reference", {
            "schema_name": "shared_channel_reference",
            "schema_version": CONTRACT_VERSION,
            "studio_channel_id": studio_channel_id,
            "channel_id": studio_channel_id,
            "external_youtube_channel_id": external_id,
            "display_name": display_name,
            "channel_classification": "OWNED_CHANNEL",
            "market": market.strip() if market and market.strip() else None,
            "language": language.strip() if language and language.strip() else None,
            "owning_domain": "learning-system",
            "lifecycle_status": "ACTIVE",
            "created_at": timestamp,
            "validated_at": timestamp,
        })
        connection = self.contracts.validate("data_connection_reference", {
            "schema_name": "data_connection_reference",
            "schema_version": CONTRACT_VERSION,
            "connection_id": stable_id("manual_import", studio_channel_id),
            "connection_type": "MANUAL_IMPORT",
            "studio_channel_ids": [studio_channel_id],
            "authorized_account_scope": None,
            "authorization_classification": "MANUAL_OPERATOR_SUPPLIED",
            "status": "ACTIVE",
            "created_at": timestamp,
            "validated_at": timestamp,
            "revoked_at": None,
        })
        record = {"channel": channel, "connection": connection, "updated_at": timestamp}
        registry["channels"].append(record)
        write_json(self.registry_path, registry)
        return record

    def update_channel_metadata(
        self,
        studio_channel_id: str,
        display_name: str,
        market: str | None = None,
        language: str | None = None,
    ) -> dict[str, Any]:
        display_name = display_name.strip()
        if not display_name:
            raise ValueError("display name is required")
        for value in (display_name, market, language):
            if value:
                reject_secret_text(value)
        registry = self._registry()
        for record in registry["channels"]:
            channel = record["channel"]
            if channel["studio_channel_id"] != studio_channel_id:
                continue
            channel["display_name"] = display_name
            channel["market"] = market.strip() if market and market.strip() else None
            channel["language"] = language.strip() if language and language.strip() else None
            record["updated_at"] = self._timestamp()
            self.contracts.validate("shared_channel_reference", channel)
            write_json(self.registry_path, registry)
            return record
        raise ValueError("owned channel is not registered")

    def _channel(self, studio_channel_id: str) -> dict[str, Any]:
        for record in self.list_channels():
            if record["channel"]["studio_channel_id"] == studio_channel_id:
                return record
        raise ValueError("owned channel is not registered")

    def preview_import(self, studio_channel_id: str, filename: str, content: str) -> dict[str, Any]:
        channel = self._channel(studio_channel_id)["channel"]
        parsed = parse_import(
            filename,
            content,
            studio_channel_id,
            channel["external_youtube_channel_id"],
        )
        return self._preview(parsed, channel)

    def _preview(self, parsed: ParsedImport, channel: dict[str, Any]) -> dict[str, Any]:
        missing_cells = sum(
            1 for row in parsed.rows for field in METRIC_COLUMNS if row[field] is None
        )
        return {
            "studio_channel_id": channel["studio_channel_id"],
            "channel_display_name": channel["display_name"],
            "source_name": parsed.source_name,
            "source_sha256": parsed.source_sha256,
            "row_count": len(parsed.rows),
            "video_count": len({row["video_id"] for row in parsed.rows}),
            "date_range": {"start_date": parsed.start_date, "end_date": parsed.end_date},
            "collected_categories": list(parsed.collected_categories),
            "unavailable_categories": list(parsed.unavailable_categories),
            "missing_cell_count": missing_cells,
            "duplicate_rows_removed": parsed.duplicate_rows_removed,
            "writes_performed": False,
        }

    def confirm_import(
        self,
        studio_channel_id: str,
        filename: str,
        content: str,
        expected_source_sha256: str,
        collection_mode: str = "FULL",
    ) -> dict[str, Any]:
        record = self._channel(studio_channel_id)
        channel = record["channel"]
        parsed = parse_import(filename, content, studio_channel_id, channel["external_youtube_channel_id"])
        if parsed.source_sha256 != expected_source_sha256:
            raise ValueError("source changed after preview")
        if collection_mode not in {"FULL", "INCREMENTAL"}:
            raise ValueError("collection mode must be FULL or INCREMENTAL")
        dataset_id = stable_id(
            "owned_dataset",
            studio_channel_id,
            parsed.source_sha256,
            IMPORT_RECORD_SCHEMA,
            collection_mode,
        )
        final_dir = self.root / "datasets" / dataset_id.replace(":", "_")
        if final_dir.exists():
            return {"dataset": read_json(final_dir / "dataset_manifest.json"), "deduplicated": True}

        timestamp = self._timestamp()
        job_id = stable_id("manual_collection_job", dataset_id)
        normalized = csv_bytes(parsed.rows, NORMALIZED_COLUMNS)
        videos = self._video_csv(parsed.rows)
        missing = self._missing_csv(parsed.rows)
        content_hash = _sha256(normalized)
        freshness = _freshness(parsed.end_date, self.now())
        partial_categories = [
            field for field in sorted(METRIC_COLUMNS)
            if field in parsed.collected_categories and any(row[field] is None for row in parsed.rows)
        ]
        missing_cell_count = sum(
            1 for row in parsed.rows for field in METRIC_COLUMNS if row[field] is None
        )
        missing_data = [
            {"category": category, "status": "UNAVAILABLE", "reason": "Metric was absent from the owner-supplied file."}
            for category in parsed.unavailable_categories
        ]
        job = self.contracts.validate("collection_job_record", {
            "schema_name": "collection_job_record",
            "schema_version": CONTRACT_VERSION,
            "collection_job_id": job_id,
            "owner_system": "learning-system",
            "connection_ids": [record["connection"]["connection_id"]],
            "selected_studio_channel_ids": [studio_channel_id],
            "cohort_id": None,
            "requested_date_range": {"start_date": parsed.start_date, "end_date": parsed.end_date},
            "requested_data_categories": list(parsed.requested_categories),
            "collection_mode": collection_mode,
            "include_comments": False,
            "lifecycle_status": "COMPLETED",
            "created_at": timestamp,
            "started_at": timestamp,
            "completed_at": timestamp,
            "checkpoint_reference": None,
            "quota_report": {
                "status": "NOT_APPLICABLE",
                "units_requested": None,
                "units_consumed": None,
                "partial_result": False,
            },
            "failure_summary": None,
            "result_dataset_ids": [dataset_id],
        })
        dataset = self.contracts.validate("dataset_manifest", {
            "schema_name": "dataset_manifest",
            "schema_version": CONTRACT_VERSION,
            "dataset_id": dataset_id,
            "producing_system": "learning-system",
            "dataset_type": "OWNED_CHANNEL_DATASET",
            "included_channels": [{
                "studio_channel_id": studio_channel_id,
                "channel_classification": "OWNED_CHANNEL",
            }],
            "source_classifications": ["MANUAL_IMPORT"],
            "data_access_classification": "MANUAL_IMPORT",
            "data_categories": list(parsed.collected_categories) or ["identity"],
            "collection_period": {"start_date": parsed.start_date, "end_date": parsed.end_date},
            "collected_at": timestamp,
            "data_date_range": {"start_date": parsed.start_date, "end_date": parsed.end_date},
            "record_schema_id": "owned_channel_daily_metrics/1.0.0",
            "file_count": 4,
            "row_count": len(parsed.rows),
            "completeness_status": "COMPLETE" if not missing_data and not partial_categories else "PARTIAL",
            "freshness_status": freshness,
            "missing_data": missing_data,
            "collection_job_ids": [job_id],
            "content_sha256": content_hash,
            "integrity_status": "VERIFIED",
            "data_status": "ACTIVE",
            "parent_dataset_id": None,
        })
        coverage = self.contracts.validate("coverage_report", {
            "schema_name": "coverage_report",
            "schema_version": CONTRACT_VERSION,
            "coverage_report_id": stable_id("coverage", dataset_id),
            "dataset_id": dataset_id,
            "data_access_classification": "MANUAL_IMPORT",
            "requested_data_categories": list(parsed.requested_categories),
            "collected_data_categories": list(parsed.collected_categories),
            "unavailable_data_categories": list(parsed.unavailable_categories),
            "unsupported_data_categories": [],
            "permission_failures": [],
            "partial_collections": [
                {
                    "category": category,
                    "reason": "Metric is absent for one or more owner-supplied rows.",
                }
                for category in partial_categories
            ],
            "channel_coverage": [{
                "studio_channel_id": studio_channel_id,
                "video_count": len({row["video_id"] for row in parsed.rows}),
                "date_range": {"start_date": parsed.start_date, "end_date": parsed.end_date},
                "row_count": len(parsed.rows),
            }],
            "row_count": len(parsed.rows),
            "freshness_status": freshness,
            "metric_availability": [
                {
                    "category": field,
                    "status": "COLLECTED" if field in parsed.collected_categories else "UNAVAILABLE",
                    "zero_value_count": sum(1 for row in parsed.rows if row[field] == 0),
                }
                for field in sorted(METRIC_COLUMNS)
            ],
            "warnings": (
                ([f"{parsed.duplicate_rows_removed} byte-identical duplicate row(s) were removed."] if parsed.duplicate_rows_removed else [])
                + ([f"{missing_cell_count} metric cell(s) were unavailable in the owner-supplied file."] if missing_cell_count else [])
            ),
            "collection_errors": [],
            "created_at": timestamp,
        })
        execution = {
            "schema_name": "owned_manual_import_execution",
            "schema_version": "1.0.0",
            "source_sha256": parsed.source_sha256,
            "source_name": parsed.source_name,
            "source_byte_size": len(parsed.source_bytes),
            "source_channel_identity": {
                "studio_channel_id": studio_channel_id,
                "external_youtube_channel_id": channel["external_youtube_channel_id"],
            },
            "normalized_content_sha256": content_hash,
            "requested_categories": list(parsed.requested_categories),
            "collected_categories": list(parsed.collected_categories),
            "unavailable_categories": list(parsed.unavailable_categories),
            "row_count": len(parsed.rows),
            "duplicate_rows_removed": parsed.duplicate_rows_removed,
            "warnings": coverage["warnings"],
            "original_input_descriptor_path": "original_input_descriptor.json",
            "network_requests": 0,
            "credential_access": False,
            "created_at": timestamp,
        }
        source_descriptor = self.contracts.validate("portable_file_descriptor", {
            "schema_name": "portable_file_descriptor",
            "schema_version": CONTRACT_VERSION,
            "role": "DATA",
            "storage_location": f"source/{parsed.source_name}",
            "media_type": "text/csv" if parsed.source_name.casefold().endswith(".csv") else "application/json",
            "file_format": Path(parsed.source_name).suffix.lstrip(".").upper(),
            "byte_size": len(parsed.source_bytes),
            "checksum": parsed.source_sha256,
            "row_count": len(parsed.rows),
            "studio_channel_ids": [studio_channel_id],
            "dataset_ids": [dataset_id],
            "data_access_classification": "MANUAL_IMPORT",
            "data_origin_classification": "MANUAL_IMPORTED_DATA",
            "evidence_status": "UNVERIFIED",
            "approval_status": "NOT_REQUIRED",
            "automatic_research_writeback": False,
            "compression": None,
        })

        final_dir.parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=f".{final_dir.name}.", dir=final_dir.parent))
        try:
            (temporary / "normalized").mkdir()
            (temporary / "source").mkdir()
            _write_bytes(temporary / "normalized" / "daily_metrics.csv", normalized)
            _write_bytes(temporary / "normalized" / "videos.csv", videos)
            _write_bytes(temporary / "normalized" / "missing_data.csv", missing)
            _write_bytes(temporary / "source" / parsed.source_name, parsed.source_bytes)
            write_json(temporary / "collection_job.json", job)
            write_json(temporary / "coverage_report.json", coverage)
            write_json(temporary / "import_execution.json", execution)
            write_json(temporary / "original_input_descriptor.json", source_descriptor)
            write_json(temporary / "dataset_manifest.json", dataset)
            os.replace(temporary, final_dir)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
        return {"dataset": dataset, "deduplicated": False}

    @staticmethod
    def _video_csv(rows: tuple[dict[str, Any], ...]) -> bytes:
        unique = {(row["studio_channel_id"], row["youtube_channel_id"], row["video_id"]) for row in rows}
        payload = tuple(
            {"studio_channel_id": item[0], "youtube_channel_id": item[1], "video_id": item[2]}
            for item in sorted(unique)
        )
        return csv_bytes(payload, ["studio_channel_id", "youtube_channel_id", "video_id"])

    @staticmethod
    def _missing_csv(rows: tuple[dict[str, Any], ...]) -> bytes:
        payload = tuple(
            {"video_id": row["video_id"], "observed_date": row["observed_date"], "metric": field, "status": "UNAVAILABLE"}
            for row in rows for field in sorted(METRIC_COLUMNS) if row[field] is None
        )
        return csv_bytes(payload, ["video_id", "observed_date", "metric", "status"])

    def list_datasets(
        self,
        studio_channel_id: str | None = None,
        management_status: str | None = None,
    ) -> list[dict[str, Any]]:
        datasets: list[dict[str, Any]] = []
        for path in (self.root / "datasets").glob("*/dataset_manifest.json"):
            manifest = read_json(path)
            if studio_channel_id and manifest["included_channels"][0]["studio_channel_id"] != studio_channel_id:
                continue
            archive_path = self.root / "archive_requests" / f"{manifest['dataset_id'].replace(':', '_')}.json"
            status = "ARCHIVE_REQUESTED" if archive_path.exists() else manifest["data_status"]
            if management_status and status != management_status:
                continue
            item = dict(manifest)
            item["management_status"] = status
            datasets.append(item)
        return sorted(datasets, key=lambda item: (item["collected_at"], item["dataset_id"]), reverse=True)

    def dataset_detail(self, dataset_id: str) -> dict[str, Any]:
        path = self.root / "datasets" / dataset_id.replace(":", "_")
        if not path.is_dir():
            raise ValueError("dataset was not found")
        detail = {
            "manifest": read_json(path / "dataset_manifest.json"),
            "coverage": read_json(path / "coverage_report.json"),
            "job": read_json(path / "collection_job.json"),
        }
        if (path / "import_execution.json").exists():
            detail["execution"] = read_json(path / "import_execution.json")
            detail["source_descriptor"] = read_json(path / "original_input_descriptor.json")
        elif (path / "reporting_execution.json").exists():
            detail["execution"] = read_json(path / "reporting_execution.json")
            detail["source_descriptor"] = read_json(path / "source_descriptor.json")
            detail["reporting_coverage"] = read_json(path / "reporting_coverage.json")
        else:
            detail["execution"] = read_json(path / "live_execution.json")
            detail["source_descriptor"] = read_json(path / "source_descriptor.json")
        return detail

    def list_collection_jobs(self) -> list[dict[str, Any]]:
        jobs: dict[str, dict[str, Any]] = {}
        for path in (self.root / "datasets").glob("*/collection_job.json"):
            job = read_json(path)
            dataset_dir = path.parent
            manifest = read_json(dataset_dir / "dataset_manifest.json")
            execution_path = next(
                path for path in (
                    dataset_dir / "reporting_execution.json",
                    dataset_dir / "live_execution.json",
                    dataset_dir / "import_execution.json",
                )
                if path.exists()
            )
            execution = read_json(execution_path)
            jobs[job["collection_job_id"]] = self._collection_job_view(
                job,
                manifest,
                execution,
            )
        for path in (self.root / "live_jobs").glob("*/checkpoint.json"):
            state = read_json(path)
            job_id = state.get("job_id")
            if not job_id or job_id in jobs:
                continue
            channel_id = str(state.get("studio_channel_id", ""))
            dataset_id = state.get("published_dataset_id")
            dataset_exists = bool(
                dataset_id
                and (self.root / "datasets" / str(dataset_id).replace(":", "_")).is_dir()
            )
            status = str(state.get("status", "PARTIAL"))
            resumable = status == "PARTIAL" and not dataset_id
            jobs[job_id] = {
                "technical_job_id": job_id,
                "channel": {
                    "studio_channel_id": channel_id,
                    "display_name": self._channel_name(channel_id),
                },
                "collection_type": "LIVE",
                "status": status,
                "requested_categories": list(state.get("categories", [])),
                "date_range": {
                    "start_date": state.get("start_date"),
                    "end_date": state.get("end_date"),
                },
                "started_at": state.get("created_at"),
                "completed_at": state.get("completed_at"),
                "request_count": int(state.get("request_count", 0)),
                "retry_count": int(state.get("retry_count", 0)),
                "result_dataset": {
                    "dataset_id": dataset_id,
                    "exists": dataset_exists,
                },
                "partial_resumable_state": (
                    "RESUMABLE"
                    if resumable
                    else "PARTIAL_FINALIZED"
                    if status == "PARTIAL"
                    else "NOT_APPLICABLE"
                ),
                "resumable": resumable,
                "recovery_state": state.get("recovery_state"),
                "failure_summary": self._safe_failure_summary(state.get("failures")),
            }
        for path in (self.root / "reporting_jobs").glob("*/state.json"):
            state = read_json(path)
            job_id = state["reporting_job_id"]
            reports = state.get("reports", [])
            result_ids = list(state.get("dataset_ids", []))
            rejection_candidates = [
                report["latest_rejection"]
                for report in reports
                if isinstance(report.get("latest_rejection"), dict)
            ]
            latest_rejection = max(
                rejection_candidates,
                key=lambda item: str(item.get("attempted_at", "")),
                default=None,
            )
            jobs[job_id] = {
                "technical_job_id": job_id,
                "channel": {
                    "studio_channel_id": state["studio_channel_id"],
                    "display_name": self._channel_name(state["studio_channel_id"]),
                },
                "collection_type": "REPORTING_API",
                "status": state["status"],
                "requested_categories": [
                    f"reporting:{state['report_type']['report_type_id']}"
                ],
                "date_range": dict(state["requested_date_range"]),
                "started_at": state["created_at"],
                "completed_at": (
                    state["updated_at"] if state["status"] == "COMPLETE" else None
                ),
                "request_count": int(state.get("request_count", 0)),
                "retry_count": int(state.get("retry_count", 0)),
                "logical_download_operations": int(
                    state.get("logical_download_operations", 0)
                ),
                "protected_http_attempts": int(
                    state.get("protected_http_attempts", 0)
                ),
                "token_refresh_requests": int(
                    state.get("token_refresh_requests", 0)
                ),
                "auth_refresh_replays": int(
                    state.get("auth_refresh_replays", 0)
                ),
                "provider_retries": int(state.get("provider_retries", 0)),
                "validation_rejections": int(
                    state.get(
                        "validation_rejections",
                        state.get("validation_rejection_count", 0),
                    )
                ),
                "result_dataset": {
                    "dataset_id": result_ids[-1] if result_ids else None,
                    "exists": bool(
                        result_ids
                        and (
                            self.root
                            / "datasets"
                            / result_ids[-1].replace(":", "_")
                        ).is_dir()
                    ),
                },
                "partial_resumable_state": (
                    "RESUMABLE" if state["status"] == "PARTIAL"
                    else "NOT_APPLICABLE"
                ),
                "resumable": state["status"] == "PARTIAL",
                "recovery_state": None,
                "failure_summary": (
                    latest_rejection["failure_summary"]
                    if latest_rejection
                    else
                    "Official bulk report is delayed."
                    if state["status"] == "WAITING_FOR_REPORT"
                    else "A bulk report download can be resumed."
                    if state["status"] == "PARTIAL"
                    else None
                ),
                "reporting_summary": {
                    "report_type_name": state["report_type"]["name"],
                    "reports_available": len(reports),
                    "reports_downloaded": len(result_ids),
                    "validation_rejection_count": int(
                        state.get("validation_rejection_count", 0)
                    ),
                    "counter_history_complete": bool(
                        state.get("counter_history_complete", False)
                    ),
                    "latest_rejection": latest_rejection,
                    "next_action": (
                        "REFRESH_AVAILABILITY"
                        if state["status"] in {"JOB_CREATED", "WAITING_FOR_REPORT"}
                        else "RESUME_DOWNLOAD"
                        if state["status"] == "PARTIAL"
                        else "VIEW_COVERAGE"
                    ),
                },
            }
        return sorted(
            jobs.values(),
            key=lambda item: (
                item.get("started_at") or "",
                item["technical_job_id"],
            ),
            reverse=True,
        )

    def _collection_job_view(
        self,
        job: dict[str, Any],
        manifest: dict[str, Any],
        execution: dict[str, Any],
    ) -> dict[str, Any]:
        channel_id = job["selected_studio_channel_ids"][0]
        dataset_id = (
            job["result_dataset_ids"][0]
            if job.get("result_dataset_ids")
            else None
        )
        dataset_exists = bool(
            dataset_id
            and (self.root / "datasets" / dataset_id.replace(":", "_")).is_dir()
        )
        is_reporting = any(
            str(category).startswith("reporting:")
            for category in job["requested_data_categories"]
        )
        is_live = manifest["data_access_classification"] == "OWNED_AUTHORIZED"
        status = job["lifecycle_status"]
        return {
            "technical_job_id": job["collection_job_id"],
            "channel": {
                "studio_channel_id": channel_id,
                "display_name": self._channel_name(channel_id),
            },
            "collection_type": (
                "REPORTING_API" if is_reporting
                else "LIVE" if is_live
                else "MANUAL_IMPORT"
            ),
            "status": status,
            "requested_categories": list(job["requested_data_categories"]),
            "date_range": dict(job["requested_date_range"]),
            "started_at": job.get("started_at"),
            "completed_at": job.get("completed_at"),
            "request_count": (
                int(job["quota_report"]["units_consumed"])
                if job["quota_report"].get("units_consumed") is not None
                else int(execution.get("network_requests", 0))
            ),
            "retry_count": int(execution.get("retry_count", 0)),
            "result_dataset": {
                "dataset_id": dataset_id,
                "exists": dataset_exists,
            },
            "partial_resumable_state": (
                "PARTIAL_FINALIZED" if status == "PARTIAL" else "NOT_APPLICABLE"
            ),
            "resumable": False,
            "recovery_state": None,
            "failure_summary": self._safe_failure_summary(job.get("failure_summary")),
        }

    def _channel_name(self, studio_channel_id: str) -> str:
        try:
            return self._channel(studio_channel_id)["channel"]["display_name"]
        except ValueError:
            return "Unknown channel"

    @staticmethod
    def _safe_failure_summary(value: Any) -> str | None:
        if not value:
            return None
        text = (
            ", ".join(str(item) for item in value)
            if isinstance(value, list)
            else str(value)
        ).strip()
        reject_secret_text(text)
        return text or None

    def request_archive(self, dataset_id: str, reason: str) -> dict[str, Any]:
        self.dataset_detail(dataset_id)
        reason = reason.strip()
        if not reason:
            raise ValueError("archive reason is required")
        record = {
            "schema_name": "dataset_archive_request",
            "schema_version": "1.0.0",
            "dataset_id": dataset_id,
            "reason": reason,
            "status": "REQUESTED",
            "requested_at": self._timestamp(),
        }
        path = self.root / "archive_requests" / f"{dataset_id.replace(':', '_')}.json"
        if path.exists():
            return read_json(path)
        write_json(path, record)
        return record

    def create_export(self, dataset_ids: list[str]) -> dict[str, Any]:
        unique_ids = sorted(set(dataset_ids))
        if not unique_ids:
            raise ValueError("select at least one dataset")
        details = [self.dataset_detail(dataset_id) for dataset_id in unique_ids]
        manifests = [item["manifest"] for item in details]
        if any(item["dataset_type"] != "OWNED_CHANNEL_DATASET" for item in manifests):
            raise ValueError("Owned Channel Data Pack accepts owned datasets only")
        export_id = stable_id(
            "owned_channel_data_pack",
            EXPORT_REVISION,
            *unique_ids,
        )
        export_dir = self.root / "exports" / export_id.replace(":", "_")
        zip_path = export_dir / "owned_channel_data_pack.zip"
        if zip_path.exists():
            return {"manifest": read_json(export_dir / "export_manifest.json"), "zip_path": str(zip_path), "deduplicated": True}
        timestamp = self._timestamp()
        members = self._export_members(details)
        checksums = "".join(f"{_sha256(data)}  {name}\n" for name, data in sorted(members.items()))
        members["checksums.sha256"] = checksums.encode("utf-8")
        descriptors = [
            self._descriptor(name, data, manifests)
            for name, data in sorted(members.items())
        ]
        export_manifest = self.contracts.validate("export_manifest", {
            "schema_name": "export_manifest",
            "schema_version": CONTRACT_VERSION,
            "export_id": export_id,
            "export_profile": "OWNED_CHANNEL_DATA_PACK",
            "source_datasets": [{
                "dataset_id": item["dataset_id"],
                "dataset_type": item["dataset_type"],
                "producing_system": item["producing_system"],
                "data_access_classification": item["data_access_classification"],
            } for item in manifests],
            "created_at": timestamp,
            "producing_system": "learning-system",
            "files": descriptors,
            "coverage_report_path": "coverage_report.json",
            "readme_path": "README.md",
            "data_dictionary_path": "data_dictionary.csv",
            "analysis_guide_path": "AI_ANALYSIS_GUIDE.md",
            "checksums_path": "checksums.sha256",
            "channel_index_path": "channels.csv",
            "video_index_path": "videos.csv",
            "missing_data_report_path": "missing_data.csv",
            "split_export": None,
            "integrity_status": "VERIFIED",
            "no_secrets": True,
            "external_analysis_policy": {
                "classification": "EXTERNAL_ANALYSIS",
                "observed_source_data": False,
                "verified_evidence": False,
                "automatically_approved": False,
                "automatic_research_writeback": False,
            },
        })
        members["manifest.json"] = canonical_json(export_manifest).encode("utf-8")
        export_dir.parent.mkdir(parents=True, exist_ok=True)
        temporary_dir = Path(tempfile.mkdtemp(prefix=f".{export_dir.name}.", dir=export_dir.parent))
        try:
            temporary_zip = temporary_dir / "owned_channel_data_pack.zip"
            with zipfile.ZipFile(temporary_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for name, data in sorted(members.items()):
                    info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.external_attr = 0o600 << 16
                    archive.writestr(info, data)
            write_json(temporary_dir / "export_manifest.json", export_manifest)
            os.replace(temporary_dir, export_dir)
        finally:
            if temporary_dir.exists():
                shutil.rmtree(temporary_dir)
        return {"manifest": export_manifest, "zip_path": str(zip_path), "deduplicated": False}

    def _export_members(self, details: list[dict[str, Any]]) -> dict[str, bytes]:
        channel_ids = sorted({item["manifest"]["included_channels"][0]["studio_channel_id"] for item in details})
        channels = [self._channel(channel_id)["channel"] for channel_id in channel_ids]
        channel_stream = io.StringIO(newline="")
        writer = csv.DictWriter(channel_stream, fieldnames=["studio_channel_id", "display_name", "external_youtube_channel_id", "market", "language"], lineterminator="\n")
        writer.writeheader()
        for channel in channels:
            writer.writerow({key: channel.get(key) or "" for key in writer.fieldnames})
        daily_parts: list[tuple[str, bytes]] = []
        video_parts: list[tuple[str, bytes]] = []
        missing_parts: list[tuple[str, bytes]] = []
        coverages: list[dict[str, Any]] = []
        optional_parts: dict[str, list[tuple[str, bytes]]] = {}
        retention_parts: dict[str, bytes] = {}
        bulk_parts: dict[str, bytes] = {}
        source_api_index: list[dict[str, Any]] = []
        bulk_dictionary_fields: dict[str, str] = {}
        has_live_dataset = any(
            item["manifest"]["data_access_classification"] == "OWNED_AUTHORIZED"
            for item in details
        )
        for index, detail in enumerate(details):
            dataset_dir = self.root / "datasets" / detail["manifest"]["dataset_id"].replace(":", "_")
            dataset_id = detail["manifest"]["dataset_id"]
            daily_parts.append((dataset_id, (dataset_dir / "normalized" / "daily_metrics.csv").read_bytes()))
            video_parts.append((dataset_id, (dataset_dir / "normalized" / "videos.csv").read_bytes()))
            missing_parts.append((dataset_id, (dataset_dir / "normalized" / "missing_data.csv").read_bytes()))
            for path in (dataset_dir / "normalized").glob("*.csv"):
                if path.name in {"daily_metrics.csv", "videos.csv", "missing_data.csv"}:
                    continue
                optional_parts.setdefault(path.name, []).append((dataset_id, path.read_bytes()))
            for path in (dataset_dir / "normalized" / "retention").glob("*.csv") if (dataset_dir / "normalized" / "retention").exists() else []:
                retention_parts[f"retention/{dataset_id.replace(':', '_')}_{path.name}"] = path.read_bytes()
            for path in (dataset_dir / "normalized" / "bulk_reports").glob("*/*.csv") if (dataset_dir / "normalized" / "bulk_reports").exists() else []:
                portable = path.relative_to(dataset_dir / "normalized").as_posix()
                bulk_parts[portable] = path.read_bytes()
                reader = csv.reader(io.StringIO(path.read_text(encoding="utf-8-sig")))
                for field in next(reader, []):
                    bulk_dictionary_fields.setdefault(
                        field,
                        "Official YouTube Reporting API field preserved without interpretation.",
                    )
            source = detail.get("source_descriptor", {})
            source_apis = (
                ["YOUTUBE_REPORTING_API"]
                if detail.get("execution", {}).get("source_api") == "YOUTUBE_REPORTING_API"
                else ["MANUAL_IMPORT"]
                if detail["manifest"]["data_access_classification"] == "MANUAL_IMPORT"
                else ["YOUTUBE_DATA_API", "YOUTUBE_ANALYTICS_API"]
            )
            source_api_index.append({
                "dataset_id": dataset_id,
                "source_apis": source_apis,
                "report_type_id": source.get("report_type_id"),
                "remote_job_id": source.get("remote_job_id"),
                "remote_report_id": source.get("remote_report_id"),
            })
            coverages.append(detail["coverage"])
        daily_data = self._merge_csv(daily_parts, has_live_dataset)
        videos_data = self._merge_csv(video_parts, has_live_dataset)
        missing_data = self._merge_csv(missing_parts, has_live_dataset)
        dictionary = (
            "field,classification,description\n"
            "views,OBSERVED_EVIDENCE,Imported or authorized channel view count; zero is a valid value.\n"
            "estimatedMinutesWatched,OBSERVED_EVIDENCE,Authorized Analytics report metric when present.\n"
            "observed_date,OBSERVED_EVIDENCE,Date attached to a supplied or authorized metric row.\n"
            "missing status,DATA_BOUNDARY,UNAVAILABLE means absent from the supplied file.\n"
        )
        if bulk_dictionary_fields:
            dictionary += "".join(
                f"{field},OBSERVED_EVIDENCE,{description}\n"
                for field, description in sorted(bulk_dictionary_fields.items())
            )
        readme = (
            "# Owned Channel Data Pack\n\n"
            "This pack contains owned-channel data from the explicitly labeled manual "
            "or authorized source datasets. It contains no credentials, diagnosis, "
            "or automatic Research writeback.\n"
        )
        guide = (
            "# AI Analysis Guide\n\n"
            "Summarize only OBSERVED_EVIDENCE and explicit DATA_BOUNDARIES.\n\n"
            "- Treat CSV values as imported or authorized observations, not independently verified causal facts.\n"
            "- Treat technical calculations as derived fields, not observations.\n"
            "- Preserve missing-data boundaries and distinguish missing values from numeric zero.\n"
            "- Do not declare a causal explanation, diagnosis, win, or recommendation.\n"
            "- External analysis is unverified; automatic Research writeback is forbidden.\n"
        )
        members = {
            "README.md": readme.encode("utf-8"),
            "AI_ANALYSIS_GUIDE.md": guide.encode("utf-8"),
            "data_dictionary.csv": dictionary.encode("utf-8"),
            "coverage_report.json": canonical_json({"schema_name": "owned_export_coverage_index", "schema_version": "1.0.0", "reports": coverages}).encode("utf-8"),
            "channels.csv": channel_stream.getvalue().encode("utf-8"),
            "videos.csv": videos_data,
            "missing_data.csv": missing_data,
            "daily_metrics.csv": daily_data,
            "source_api_index.json": canonical_json({
                "schema_name": "owned_export_source_api_index",
                "schema_version": "1.0.0",
                "sources": source_api_index,
            }).encode("utf-8"),
        }
        for name, parts in optional_parts.items():
            members[name] = self._merge_csv(parts, has_live_dataset)
        members.update(retention_parts)
        members.update(bulk_parts)
        return members

    @staticmethod
    def _merge_csv(parts: list[tuple[str, bytes]], preserve_manual_bytes: bool) -> bytes:
        if not parts:
            return b""
        if preserve_manual_bytes is False and all(
            parts[0][1].decode("utf-8").splitlines()[0]
            == data.decode("utf-8").splitlines()[0]
            for _, data in parts
        ):
            first = parts[0][1].decode("utf-8")
            return (first + "\n".join(
                line for _, data in parts for line in data.decode("utf-8").splitlines()[1:] if line
            ) + "\n").encode("utf-8")
        rows: list[dict[str, str]] = []
        columns: list[str] = []
        for dataset_id, data in parts:
            reader = csv.DictReader(io.StringIO(data.decode("utf-8")))
            local_columns = reader.fieldnames or []
            if "dataset_id" not in columns:
                columns.append("dataset_id")
            for column in local_columns:
                if column not in columns:
                    columns.append(column)
            rows.extend({"dataset_id": dataset_id, **row} for row in reader)
        stream = io.StringIO(newline="")
        writer = csv.DictWriter(stream, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({column: row.get(column, "") for column in columns})
        return stream.getvalue().encode("utf-8")

    def _descriptor(self, name: str, data: bytes, manifests: list[dict[str, Any]]) -> dict[str, Any]:
        role_map = {
            "README.md": "README",
            "AI_ANALYSIS_GUIDE.md": "ANALYSIS_GUIDE",
            "data_dictionary.csv": "DATA_DICTIONARY",
            "coverage_report.json": "COVERAGE_REPORT",
            "checksums.sha256": "CHECKSUMS",
            "channels.csv": "CHANNEL_INDEX",
            "videos.csv": "VIDEO_INDEX",
            "missing_data.csv": "MISSING_DATA_REPORT",
            "daily_metrics.csv": "DATA",
            "source_api_index.json": "DATA",
        }
        media = "text/csv" if name.endswith(".csv") else "application/json" if name.endswith(".json") else "text/markdown" if name.endswith(".md") else "text/plain"
        rows = portable_row_count(name, data)
        descriptor = {
            "schema_name": "portable_file_descriptor",
            "schema_version": CONTRACT_VERSION,
            "role": role_map.get(name, "DATA"),
            "storage_location": name,
            "media_type": media,
            "file_format": Path(name).suffix.lstrip(".").upper() or "TEXT",
            "byte_size": len(data),
            "checksum": _sha256(data),
            "row_count": rows,
            "studio_channel_ids": sorted({item["included_channels"][0]["studio_channel_id"] for item in manifests}),
            "dataset_ids": sorted(item["dataset_id"] for item in manifests),
            "data_access_classification": self._descriptor_access(manifests),
            "data_origin_classification": (
                "DOCUMENTATION" if name.endswith(".md")
                else "DERIVED_TECHNICAL_FIELDS"
                if len({item["data_access_classification"] for item in manifests}) > 1
                else "OWNED_AUTHORIZED_DATA"
                if manifests[0]["data_access_classification"] == "OWNED_AUTHORIZED"
                else "MANUAL_IMPORTED_DATA"
            ),
            "evidence_status": "NOT_APPLICABLE" if name.endswith(".md") or name == "checksums.sha256" else "UNVERIFIED",
            "approval_status": "NOT_REQUIRED",
            "automatic_research_writeback": False,
            "compression": None,
        }
        return self.contracts.validate("portable_file_descriptor", descriptor)

    @staticmethod
    def _descriptor_access(manifests: list[dict[str, Any]]) -> str:
        access = {item["data_access_classification"] for item in manifests}
        return next(iter(access)) if len(access) == 1 else "MIXED_NOT_MERGED"
