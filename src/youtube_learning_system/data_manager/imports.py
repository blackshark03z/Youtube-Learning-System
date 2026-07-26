from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from ..common import reject_secret_fields
from ..schemas import validate as validate_learning_schema


MAX_INPUT_BYTES = 5 * 1024 * 1024
IDENTITY_COLUMNS = {"youtube_channel_id", "video_id", "observed_date"}
METRIC_COLUMNS = {
    "views",
    "impressions",
    "ctr",
    "watch_time_minutes",
    "average_view_duration_seconds",
    "average_percentage_viewed",
    "video_duration_seconds",
    "subscriber_views",
    "non_subscriber_views",
}
LEGACY_NUMERIC_COLUMNS = METRIC_COLUMNS | {"unique_viewers"}
LEGACY_JSON_COLUMNS = {
    "retention_checkpoints",
    "traffic_sources",
    "device_types",
    "countries",
    "restrictions",
    "technical_issues",
    "provenance",
    "source_extra_fields",
    "approximate_fields",
    "missing_fields",
}
SNAPSHOT_COLUMNS = {
    "schema_name", "schema_version", "snapshot_id", "video_id", "channel_id",
    "captured_at", "window_label", "source_type",
} | LEGACY_NUMERIC_COLUMNS | LEGACY_JSON_COLUMNS
NORMALIZED_COLUMNS = [
    "studio_channel_id", "youtube_channel_id", "video_id", "observed_date",
    *sorted(METRIC_COLUMNS),
]
SECRET_KEY_PATTERN = re.compile(
    r"(^|_)(api_?key|access_?token|refresh_?token|client_?secret|authorization|cookie|password|session_?token)($|_)",
    re.IGNORECASE,
)
SECRET_VALUE_PATTERN = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9._~-]{8,}|AIza[A-Za-z0-9_-]{20,}|"
    r"(?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|password|client[_ -]?secret)"
    r"\s*[:=]\s*\S+)",
    re.IGNORECASE,
)


def reject_secret_text(value: str) -> None:
    if SECRET_VALUE_PATTERN.search(value):
        raise ValueError("secret-like value is forbidden")


@dataclass(frozen=True)
class ParsedImport:
    source_sha256: str
    source_bytes: bytes
    source_name: str
    rows: tuple[dict[str, Any], ...]
    duplicate_rows_removed: int
    requested_categories: tuple[str, ...]
    collected_categories: tuple[str, ...]
    unavailable_categories: tuple[str, ...]
    start_date: str
    end_date: str


def _safe_name(filename: str) -> str:
    name = Path(filename).name
    if name != filename or name in {"", ".", ".."}:
        raise ValueError("invalid source filename")
    return name


def _number(value: Any, field: str) -> float | int | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field} must be numeric")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be numeric") from exc
    if parsed < 0:
        raise ValueError(f"{field} cannot be negative")
    return int(parsed) if parsed.is_integer() else parsed


def _validate_date(value: str) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise ValueError(f"invalid observed_date: {value}") from exc


def _row(
    raw: dict[str, Any],
    studio_channel_id: str,
    expected_youtube_id: str | None,
) -> dict[str, Any]:
    source_channel_id = str(raw.get("youtube_channel_id") or raw.get("channel_id") or "").strip()
    allowed_ids = {studio_channel_id}
    if expected_youtube_id:
        allowed_ids.add(expected_youtube_id)
    if source_channel_id not in allowed_ids:
        raise ValueError("imported channel does not match the selected owned channel")
    video_id = str(raw.get("video_id") or "").strip()
    if not video_id:
        raise ValueError("video_id is required")
    observed_date = str(raw.get("observed_date") or raw.get("captured_at") or "")[:10]
    normalized: dict[str, Any] = {
        "studio_channel_id": studio_channel_id,
        "youtube_channel_id": expected_youtube_id or source_channel_id,
        "video_id": video_id,
        "observed_date": _validate_date(observed_date),
    }
    metrics = raw.get("observed_metrics", {})
    for field in sorted(METRIC_COLUMNS):
        normalized[field] = _number(
            metrics.get(field) if isinstance(metrics, dict) else raw.get(field),
            field,
        )
        if field in raw:
            normalized[field] = _number(raw[field], field)
    return normalized


def _legacy_csv_snapshot(raw_row: dict[str, Any], source_name: str) -> dict[str, Any]:
    raw = {key: value for key, value in raw_row.items() if value not in (None, "")}
    metrics: dict[str, Any] = {}
    for key in list(raw):
        if key in LEGACY_NUMERIC_COLUMNS:
            metrics[key] = _number(raw.pop(key), key)
        elif key in LEGACY_JSON_COLUMNS:
            raw[key] = json.loads(raw[key])
    try:
        snapshot = {
            "schema_name": "analytics_snapshot",
            "schema_version": "1.0.0",
            "snapshot_id": raw.pop("snapshot_id"),
            "video_id": raw.pop("video_id"),
            "channel_id": raw.pop("channel_id"),
            "captured_at": raw.pop("captured_at"),
            "window_label": raw.pop("window_label"),
            "observed_metrics": metrics,
            "approximate_fields": raw.pop("approximate_fields", []),
            "source": {"type": raw.pop("source_type", "CSV_IMPORT"), "location": source_name},
            "missing_fields": raw.pop("missing_fields", []),
            "provenance": raw.pop(
                "provenance",
                [{"source": source_name, "note": "Imported CSV row"}],
            ),
            "source_extra_fields": {**raw.pop("source_extra_fields", {}), **raw},
        }
    except KeyError as exc:
        raise ValueError(f"snapshot CSV is missing required column: {exc.args[0]}") from exc
    validate_learning_schema("analytics_snapshot", snapshot)
    return snapshot


def parse_import(
    filename: str,
    content: str,
    studio_channel_id: str,
    expected_youtube_id: str | None,
) -> ParsedImport:
    source_name = _safe_name(filename)
    source_bytes = content.encode("utf-8")
    if not source_bytes:
        raise ValueError("import file is empty")
    if len(source_bytes) > MAX_INPUT_BYTES:
        raise ValueError("import file exceeds the 5 MiB offline limit")
    reject_secret_text(content)

    suffix = Path(source_name).suffix.casefold()
    raw_rows: list[dict[str, Any]]
    if suffix == ".json":
        payload = json.loads(content)
        reject_secret_fields(payload)
        if not isinstance(payload, dict) or payload.get("schema_name") != "analytics_snapshot":
            raise ValueError("JSON import must be analytics_snapshot/1.0.0")
        if payload.get("schema_version") != "1.0.0":
            raise ValueError("unsupported analytics snapshot version")
        validate_learning_schema("analytics_snapshot", payload)
        raw_rows = [payload]
    elif suffix == ".csv":
        reader = csv.DictReader(io.StringIO(content))
        fieldnames = reader.fieldnames or []
        if any(not header for header in fieldnames):
            raise ValueError("CSV contains an empty column name")
        if len(fieldnames) != len(set(fieldnames)):
            raise ValueError("CSV contains duplicate column names")
        headers = set(fieldnames)
        for header in headers:
            if SECRET_KEY_PATTERN.search(header):
                raise ValueError(f"secret-like CSV column is forbidden: {header}")
        rows = list(reader)
        if not rows:
            raise ValueError("CSV import has no data rows")
        if IDENTITY_COLUMNS.issubset(headers):
            unknown = headers - IDENTITY_COLUMNS - METRIC_COLUMNS
            if unknown:
                raise ValueError(f"unsupported CSV columns: {', '.join(sorted(unknown))}")
            raw_rows = rows
        else:
            unknown = headers - SNAPSHOT_COLUMNS
            if unknown:
                raise ValueError(f"unsupported snapshot CSV columns: {', '.join(sorted(unknown))}")
            if len(rows) != 1:
                raise ValueError("snapshot CSV must contain exactly one row")
            raw_rows = [_legacy_csv_snapshot(rows[0], source_name)]
    else:
        raise ValueError("only .json and .csv imports are supported")

    normalized_rows = [_row(item, studio_channel_id, expected_youtube_id) for item in raw_rows]
    unique: dict[str, dict[str, Any]] = {}
    duplicate_count = 0
    for item in normalized_rows:
        key = json.dumps(item, sort_keys=True, separators=(",", ":"))
        identity = f"{item['video_id']}\x1f{item['observed_date']}"
        if identity in unique:
            existing = json.dumps(unique[identity], sort_keys=True, separators=(",", ":"))
            if existing != key:
                raise ValueError("conflicting duplicate video/date rows")
            duplicate_count += 1
            continue
        unique[identity] = item
    rows = tuple(sorted(unique.values(), key=lambda item: (item["observed_date"], item["video_id"])))
    dates = [item["observed_date"] for item in rows]
    collected = tuple(
        field for field in sorted(METRIC_COLUMNS)
        if any(item[field] is not None for item in rows)
    )
    unavailable = tuple(field for field in sorted(METRIC_COLUMNS) if field not in collected)
    return ParsedImport(
        source_sha256=hashlib.sha256(source_bytes).hexdigest(),
        source_bytes=source_bytes,
        source_name=source_name,
        rows=rows,
        duplicate_rows_removed=duplicate_count,
        requested_categories=tuple(sorted(METRIC_COLUMNS)),
        collected_categories=collected,
        unavailable_categories=unavailable,
        start_date=min(dates),
        end_date=max(dates),
    )


def csv_bytes(rows: tuple[dict[str, Any], ...], columns: list[str]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: "" if row.get(key) is None else row.get(key) for key in columns})
    return stream.getvalue().encode("utf-8")
