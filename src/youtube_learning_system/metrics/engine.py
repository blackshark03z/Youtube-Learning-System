from __future__ import annotations

from typing import Any

from ..common import parse_utc, stable_id
from ..schemas import validate


def _share(values: dict[str, Any] | None) -> dict[str, float]:
    clean = {str(key): float(value) for key, value in (values or {}).items() if float(value) >= 0}
    total = sum(clean.values())
    return {key: round(value / total, 6) for key, value in clean.items()} if total else {}


def _retention(metrics: dict[str, Any]) -> tuple[dict[str, float], dict[str, float]]:
    checkpoints = {str(key): float(value) for key, value in metrics.get("retention_checkpoints", {}).items()}
    ordered = sorted(checkpoints, key=lambda key: float(key.rstrip("s%")))
    drops = {f"{left}_to_{right}": round(checkpoints[left] - checkpoints[right], 4) for left, right in zip(ordered, ordered[1:])}
    return checkpoints, drops


def snapshot_delta(current: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, float]:
    if not previous:
        return {}
    output: dict[str, float] = {}
    for key in ("impressions", "views", "unique_viewers", "watch_time_minutes"):
        if key in current and key in previous:
            output[key] = round(float(current[key]) - float(previous[key]), 6)
    return output


def normalize_metrics(snapshot: dict[str, Any], previous: dict[str, Any] | None = None) -> dict[str, Any]:
    observed = dict(snapshot["observed_metrics"])
    views = observed.get("views")
    impressions = observed.get("impressions")
    derived: dict[str, Any] = {
        "ctr_calculated": round(float(views) / float(impressions) * 100, 6) if views is not None and impressions else None,
        "views_per_impression": round(float(views) / float(impressions), 8) if views is not None and impressions else None,
        "views_per_hour": None,
        "average_view_duration_seconds_calculated": None,
        "average_percentage_viewed_calculated": None,
        "retention_checkpoints": {},
        "retention_drops": {},
        "traffic_source_shares": _share(observed.get("traffic_sources")),
        "device_shares": _share(observed.get("device_types")),
        "country_shares": _share(observed.get("countries")),
        "subscriber_shares": _share({"subscriber": observed.get("subscriber_views", 0), "non_subscriber": observed.get("non_subscriber_views", 0)}),
        "snapshot_deltas": snapshot_delta(observed, previous.get("observed_metrics") if previous else None),
        "validation_warnings": [],
    }
    if observed.get("upload_timestamp") and views is not None:
        hours = (parse_utc(snapshot["captured_at"]) - parse_utc(observed["upload_timestamp"])).total_seconds() / 3600
        derived["views_per_hour"] = round(float(views) / hours, 6) if hours > 0 else None
    if observed.get("watch_time_minutes") is not None and views:
        derived["average_view_duration_seconds_calculated"] = round(float(observed["watch_time_minutes"]) * 60 / float(views), 6)
    duration = observed.get("video_duration_seconds")
    average = observed.get("average_view_duration_seconds", derived["average_view_duration_seconds_calculated"])
    if duration and average is not None:
        derived["average_percentage_viewed_calculated"] = round(float(average) / float(duration) * 100, 6)
    retention, drops = _retention(observed)
    derived["retention_checkpoints"], derived["retention_drops"] = retention, drops
    if observed.get("ctr") is not None and derived["ctr_calculated"] is not None and abs(float(observed["ctr"]) - derived["ctr_calculated"]) > 0.5:
        derived["validation_warnings"].append("SUPPLIED_CTR_DIFFERS_FROM_VIEWS_PER_IMPRESSION")
    normalized = {
        "schema_name": "normalized_video_metrics", "schema_version": "1.0.0",
        "normalized_metrics_id": stable_id("normalized", snapshot["snapshot_id"]),
        "snapshot_id": snapshot["snapshot_id"], "video_id": snapshot["video_id"], "channel_id": snapshot["channel_id"],
        "captured_at": snapshot["captured_at"], "observed_metrics": observed, "derived_metrics": derived,
        "missing_fields": list(snapshot["missing_fields"]), "approximate_fields": list(snapshot.get("approximate_fields", [])),
        "provenance": list(snapshot["provenance"]), "source_extra_fields": dict(snapshot.get("source_extra_fields", {})),
    }
    return validate("normalized_video_metrics", normalized)
