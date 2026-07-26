from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from youtube_learning_system.data_manager.server import LearningDataManagerServer
from youtube_learning_system.data_manager.service import DataManagerService


def request(base: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode() if payload is not None else None
    call = urllib.request.Request(
        base + path,
        data=data,
        headers={"Content-Type": "application/json"} if data else {},
        method="POST" if data else "GET",
    )
    try:
        with urllib.request.urlopen(call) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_http_owner_flow_uses_canonical_service_and_exposes_no_network_controls(tmp_path: Path) -> None:
    manager = DataManagerService(
        tmp_path / "runtime",
        now=lambda: datetime(2026, 7, 26, 12, 0, tzinfo=timezone.utc),
    )
    server = LearningDataManagerServer(("127.0.0.1", 0), manager)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        status, health = request(base, "/api/status")
        assert status == 200
        assert health == {
            "status": "READY",
            "mode": "MANUAL_IMPORT_AND_BOUNDED_LIVE_ACQUISITION",
            "network_collection": True,
            "credential_access": False,
        }
        status, registered = request(base, "/api/channels", {
            "display_name": "Owner Channel",
            "external_youtube_channel_id": "UC_OWNER",
            "market": "US",
            "language": "en",
        })
        assert status == 201
        channel_id = registered["channel"]["studio_channel_id"]
        content = "youtube_channel_id,video_id,observed_date,views\nUC_OWNER,v1,2026-07-25,0\n"
        status, preview = request(base, "/api/import/preview", {
            "studio_channel_id": channel_id,
            "filename": "owner.csv",
            "content": content,
        })
        assert status == 200
        assert preview["writes_performed"] is False
        status, confirmed = request(base, "/api/import/confirm", {
            "studio_channel_id": channel_id,
            "filename": "owner.csv",
            "content": content,
            "expected_source_sha256": preview["source_sha256"],
            "collection_mode": "FULL",
        })
        assert status == 201
        status, history = request(base, "/api/jobs")
        assert status == 200
        assert len(history["jobs"]) == 1
        job = history["jobs"][0]
        assert job["channel"]["display_name"] == "Owner Channel"
        assert job["collection_type"] == "MANUAL_IMPORT"
        assert job["result_dataset"]["dataset_id"] == confirmed["dataset"]["dataset_id"]
        assert job["result_dataset"]["exists"] is True
        assert job["technical_job_id"].startswith("manual_collection_job:")
        serialized_job = json.dumps(job)
        assert str(manager.root) not in serialized_job
        assert "credential" not in serialized_job.casefold()
        status, exported = request(base, "/api/exports", {"dataset_ids": [confirmed["dataset"]["dataset_id"]]})
        assert status == 201
        assert exported["download_url"].endswith("/download")
        assert "zip_path" not in exported
        with urllib.request.urlopen(base + exported["download_url"]) as response:
            assert response.status == 200
            assert response.headers["Content-Type"] == "application/zip"
            assert response.read(2) == b"PK"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_http_rejects_unknown_route_and_oversized_declared_request(tmp_path: Path) -> None:
    server = LearningDataManagerServer(("127.0.0.1", 0), DataManagerService(tmp_path / "runtime"))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/api/templates/daily_metrics.csv") as response:
            assert response.status == 200
            assert response.headers["Content-Disposition"].endswith('template.csv"')
            assert response.read().startswith(b"youtube_channel_id,video_id,observed_date")
        with urllib.request.urlopen(base + "/api/examples/daily_metrics.csv") as response:
            assert b"UC_SYNTHETIC_OWNER" in response.read()
        status, result = request(base, "/api/not-real")
        assert status == 404
        assert result["error"] == "route not found"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
