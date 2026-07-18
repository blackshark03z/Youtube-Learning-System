from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture
def snapshot() -> dict:
    return {
        "schema_name": "analytics_snapshot", "schema_version": "1.0.0",
        "snapshot_id": "snapshot_fixture_001", "video_id": "video_fixture_001", "channel_id": "channel_fixture_001",
        "captured_at": "2026-07-18T00:00:00Z", "window_label": "T24H",
        "observed_metrics": {
            "impressions": 2000, "views": 200, "unique_viewers": 180, "ctr": 5.0,
            "watch_time_minutes": 1000, "video_duration_seconds": 600,
            "upload_timestamp": "2026-07-17T00:00:00Z",
            "retention_checkpoints": {"0": 100, "15": 80, "30": 60, "60": 50},
            "traffic_sources": {"browse": 70, "search": 30}, "device_types": {"mobile": 80, "desktop": 20},
            "countries": {"US": 60, "GB": 40}, "subscriber_views": 40, "non_subscriber_views": 160,
            "restrictions": [], "technical_issues": [],
        },
        "approximate_fields": [], "source": {"type": "TEST", "location": "fixture"}, "missing_fields": [],
        "provenance": [{"source": "test fixture"}], "source_extra_fields": {},
    }


@pytest.fixture
def identity_file(tmp_path: Path) -> Path:
    package = tmp_path / "publishing_package.md"
    package.write_text("# Fixture Package\n", encoding="utf-8")
    value = {
        "portfolio_id": "portfolio_fixture", "channel_id": "channel_fixture_001", "youtube_video_id": "video_fixture_001",
        "content_project_id": "project_fixture_001", "topic_candidate_id": "topic_fixture_001",
        "package_id": "package_fixture_001", "package_version": "1.2.3", "workflow_version": "research-system/0.5.1",
        "domain_profile": "history_long_form", "title_used": "Fixture title", "thumbnail_package_version": "1.2.3",
        "publishing_package_path": package.name,
    }
    path = tmp_path / "production_handoff.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


@pytest.fixture
def analytics_file(tmp_path: Path, snapshot: dict) -> Path:
    path = tmp_path / "analytics.json"
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    return path
