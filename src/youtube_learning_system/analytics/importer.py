from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from ..schemas import validate
from ..storage import read_json


JSON_FIELDS = {"retention_checkpoints", "traffic_sources", "device_types", "countries", "restrictions", "technical_issues", "provenance", "source_extra_fields", "approximate_fields", "missing_fields"}
NUMERIC_FIELDS = {"impressions", "views", "unique_viewers", "ctr", "watch_time_minutes", "average_view_duration_seconds", "average_percentage_viewed", "video_duration_seconds", "subscriber_views", "non_subscriber_views"}


def _csv_snapshot(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if len(rows) != 1:
        raise ValueError("analytics CSV must contain exactly one snapshot row")
    raw = {key: value for key, value in rows[0].items() if value not in (None, "")}
    metrics: dict[str, Any] = {}
    for key in list(raw):
        if key in NUMERIC_FIELDS:
            metrics[key] = float(raw.pop(key))
        elif key in JSON_FIELDS:
            raw[key] = json.loads(raw[key])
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
        "source": {"type": raw.pop("source_type", "CSV_IMPORT"), "location": path.name},
        "missing_fields": raw.pop("missing_fields", []),
        "provenance": raw.pop("provenance", [{"source": path.name, "note": "Imported CSV row"}]),
        "source_extra_fields": {**raw.pop("source_extra_fields", {}), **raw},
    }
    return snapshot


def import_snapshot(path: Path | str) -> dict[str, Any]:
    source = Path(path)
    snapshot = _csv_snapshot(source) if source.suffix.casefold() == ".csv" else read_json(source)
    if snapshot.get("schema_name") != "analytics_snapshot":
        raise ValueError("input is not an analytics_snapshot")
    observed = snapshot.get("observed_metrics", {})
    known = set(NUMERIC_FIELDS) | {"upload_timestamp", "retention_checkpoints", "traffic_sources", "device_types", "countries", "restrictions", "technical_issues"}
    extras = {key: observed.pop(key) for key in list(observed) if key not in known}
    if extras:
        snapshot.setdefault("source_extra_fields", {}).setdefault("observed_metrics", {}).update(extras)
    return validate("analytics_snapshot", snapshot)
