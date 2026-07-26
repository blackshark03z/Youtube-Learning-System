from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from youtube_learning_system.data_manager.contracts import SharedContractRegistry
from youtube_learning_system.data_manager.service import (
    DataManagerService,
    portable_row_count,
)


NOW = datetime(2026, 7, 26, 12, 0, tzinfo=timezone.utc)


def service(tmp_path: Path) -> DataManagerService:
    return DataManagerService(tmp_path / "runtime", now=lambda: NOW)


def channel(manager: DataManagerService, name: str = "Alpha", external_id: str = "UC_ALPHA") -> dict:
    return manager.register_channel(name, external_id, "US", "en")["channel"]


def csv_for(external_id: str, suffix: str = "a") -> str:
    return (
        "youtube_channel_id,video_id,observed_date,views,impressions,ctr\n"
        f"{external_id},{suffix}1,2026-07-24,0,100,0\n"
        f"{external_id},{suffix}2,2026-07-25,25,,2.5\n"
    )


def tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    if root.exists():
        for path in sorted(item for item in root.rglob("*") if item.is_file()):
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def import_dataset(manager: DataManagerService, owned_channel: dict, content: str, name: str = "input.csv") -> dict:
    preview = manager.preview_import(owned_channel["studio_channel_id"], name, content)
    return manager.confirm_import(
        owned_channel["studio_channel_id"],
        name,
        content,
        preview["source_sha256"],
    )["dataset"]


def test_vendored_milestone1_contracts_match_recorded_hashes() -> None:
    registry = SharedContractRegistry()
    manifest = json.loads((registry.root / "MANIFEST.json").read_text(encoding="utf-8"))
    assert manifest["source_commit"] == "9539bd72359ed0bd59aec75398081207f349d6c9"
    for filename, expected in manifest["files"].items():
        assert hashlib.sha256((registry.root / filename).read_bytes()).hexdigest() == expected


def test_preview_is_write_free_and_preserves_observed_zero(tmp_path: Path) -> None:
    manager = service(tmp_path)
    owned = channel(manager)
    before = tree_digest(manager.root)
    preview = manager.preview_import(owned["studio_channel_id"], "metrics.csv", csv_for("UC_ALPHA"))
    assert preview["writes_performed"] is False
    assert preview["row_count"] == 2
    assert preview["missing_cell_count"] == 13
    assert tree_digest(manager.root) == before

    dataset = import_dataset(manager, owned, csv_for("UC_ALPHA"))
    detail = manager.dataset_detail(dataset["dataset_id"])
    views = next(item for item in detail["coverage"]["metric_availability"] if item["category"] == "views")
    assert views == {"category": "views", "status": "COLLECTED", "zero_value_count": 1}


def test_import_rejects_channel_mismatch_unknown_and_secret_columns(tmp_path: Path) -> None:
    manager = service(tmp_path)
    owned = channel(manager)
    with pytest.raises(ValueError, match="does not match"):
        manager.preview_import(owned["studio_channel_id"], "wrong.csv", csv_for("UC_OTHER"))
    with pytest.raises(ValueError, match="unsupported CSV columns"):
        manager.preview_import(
            owned["studio_channel_id"],
            "unknown.csv",
            "youtube_channel_id,video_id,observed_date,views,mystery\nUC_ALPHA,v1,2026-07-25,1,x\n",
        )
    with pytest.raises(ValueError, match="secret-like CSV column"):
        manager.preview_import(
            owned["studio_channel_id"],
            "secret.csv",
            "youtube_channel_id,video_id,observed_date,views,api_key\nUC_ALPHA,v1,2026-07-25,1,nope\n",
        )
    with pytest.raises(ValueError, match="secret-like value"):
        manager.preview_import(
            owned["studio_channel_id"],
            "secret-value.csv",
            "youtube_channel_id,video_id,observed_date,views\nUC_ALPHA,v1,2026-07-25,api_key=hidden\n",
        )


def test_existing_analytics_snapshot_json_is_validated_and_imported(tmp_path: Path) -> None:
    manager = service(tmp_path)
    owned = channel(manager)
    snapshot = {
        "schema_name": "analytics_snapshot",
        "schema_version": "1.0.0",
        "snapshot_id": "snapshot_001",
        "video_id": "video_001",
        "channel_id": "UC_ALPHA",
        "captured_at": "2026-07-25T12:00:00Z",
        "window_label": "T24H",
        "observed_metrics": {"views": 0, "impressions": 100, "ctr": 0},
        "approximate_fields": [],
        "source": {"type": "MANUAL_IMPORT", "location": "owner.json"},
        "missing_fields": [],
        "provenance": [{"source": "synthetic acceptance"}],
        "source_extra_fields": {},
    }
    content = json.dumps(snapshot)
    preview = manager.preview_import(owned["studio_channel_id"], "owner.json", content)
    dataset = import_dataset(manager, owned, content, "owner.json")
    assert preview["row_count"] == 1
    assert dataset["data_access_classification"] == "MANUAL_IMPORT"
    assert manager.dataset_detail(dataset["dataset_id"])["source_descriptor"]["checksum"] == preview["source_sha256"]


def test_existing_one_row_snapshot_csv_is_schema_validated_and_imported(tmp_path: Path) -> None:
    manager = service(tmp_path)
    owned = channel(manager)
    content = (
        "snapshot_id,video_id,channel_id,captured_at,window_label,views,unique_viewers,"
        "retention_checkpoints,source_type\n"
        'snapshot_001,video_001,UC_ALPHA,2026-07-25T12:00:00Z,T24H,0,0,"{""0"":100}",MANUAL_IMPORT\n'
    )
    preview = manager.preview_import(owned["studio_channel_id"], "snapshot.csv", content)
    dataset = import_dataset(manager, owned, content, "snapshot.csv")
    assert preview["row_count"] == 1
    assert dataset["row_count"] == 1
    with pytest.raises(ValueError, match="missing required column"):
        manager.preview_import(
            owned["studio_channel_id"],
            "invalid-snapshot.csv",
            "video_id,channel_id,captured_at,window_label,views\nv1,UC_ALPHA,2026-07-25T12:00:00Z,T24H,1\n",
        )


def test_duplicate_csv_headers_are_rejected(tmp_path: Path) -> None:
    manager = service(tmp_path)
    owned = channel(manager)
    with pytest.raises(ValueError, match="duplicate column names"):
        manager.preview_import(
            owned["studio_channel_id"],
            "duplicate-header.csv",
            "youtube_channel_id,video_id,observed_date,views,views\nUC_ALPHA,v1,2026-07-25,1,2\n",
        )


def test_channel_metadata_update_preserves_identity_and_connection(tmp_path: Path) -> None:
    manager = service(tmp_path)
    original = manager.register_channel("Alpha", "UC_ALPHA", "US", "en")
    updated = manager.update_channel_metadata(
        original["channel"]["studio_channel_id"], "Alpha History", "CA", "en"
    )
    assert updated["channel"]["studio_channel_id"] == original["channel"]["studio_channel_id"]
    assert updated["channel"]["external_youtube_channel_id"] == "UC_ALPHA"
    assert updated["connection"]["connection_id"] == original["connection"]["connection_id"]
    assert updated["channel"]["display_name"] == "Alpha History"


def test_conflicting_duplicate_rejected_and_identical_duplicate_deduplicated(tmp_path: Path) -> None:
    manager = service(tmp_path)
    owned = channel(manager)
    identical = (
        "youtube_channel_id,video_id,observed_date,views\n"
        "UC_ALPHA,v1,2026-07-25,10\n"
        "UC_ALPHA,v1,2026-07-25,10\n"
    )
    preview = manager.preview_import(owned["studio_channel_id"], "same.csv", identical)
    assert preview["row_count"] == 1
    assert preview["duplicate_rows_removed"] == 1
    conflicting = identical.replace("UC_ALPHA,v1,2026-07-25,10\n", "UC_ALPHA,v1,2026-07-25,11\n", 1)
    with pytest.raises(ValueError, match="conflicting duplicate"):
        manager.preview_import(owned["studio_channel_id"], "conflict.csv", conflicting)


def test_confirm_creates_schema_valid_immutable_dataset_and_retry_is_byte_stable(tmp_path: Path) -> None:
    manager = service(tmp_path)
    owned = channel(manager)
    content = csv_for("UC_ALPHA")
    preview = manager.preview_import(owned["studio_channel_id"], "metrics.csv", content)
    first = manager.confirm_import(owned["studio_channel_id"], "metrics.csv", content, preview["source_sha256"])
    dataset_dir = manager.root / "datasets" / first["dataset"]["dataset_id"].replace(":", "_")
    before = {
        path.relative_to(dataset_dir).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in dataset_dir.rglob("*") if path.is_file()
    }
    retry = manager.confirm_import(owned["studio_channel_id"], "metrics.csv", content, preview["source_sha256"])
    after = {
        path.relative_to(dataset_dir).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in dataset_dir.rglob("*") if path.is_file()
    }
    assert first["deduplicated"] is False
    assert retry["deduplicated"] is True
    assert retry["dataset"] == first["dataset"]
    assert after == before
    detail = manager.dataset_detail(first["dataset"]["dataset_id"])
    manager.contracts.validate("dataset_manifest", detail["manifest"])
    manager.contracts.validate("coverage_report", detail["coverage"])
    manager.contracts.validate("collection_job_record", detail["job"])
    assert detail["execution"]["network_requests"] == 0
    assert detail["execution"]["credential_access"] is False


def test_failed_publication_leaves_no_partial_canonical_dataset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = service(tmp_path)
    owned = channel(manager)
    content = csv_for("UC_ALPHA")
    preview = manager.preview_import(owned["studio_channel_id"], "metrics.csv", content)
    original_replace = __import__("os").replace

    def fail_directory_replace(source, destination):
        if Path(destination).parent == manager.root / "datasets":
            raise OSError("simulated publication failure")
        return original_replace(source, destination)

    monkeypatch.setattr("youtube_learning_system.data_manager.service.os.replace", fail_directory_replace)
    with pytest.raises(OSError, match="publication failure"):
        manager.confirm_import(owned["studio_channel_id"], "metrics.csv", content, preview["source_sha256"])
    assert manager.list_datasets() == []
    assert not any((manager.root / "datasets").glob("owned_dataset_*"))
    assert not any((manager.root / "datasets").glob(".*"))


def test_two_channel_export_has_required_files_valid_checksums_and_lineage(tmp_path: Path) -> None:
    manager = service(tmp_path)
    alpha = channel(manager)
    beta = channel(manager, "Beta", "UC_BETA")
    alpha_dataset = import_dataset(manager, alpha, csv_for("UC_ALPHA", "a"), "alpha.csv")
    beta_dataset = import_dataset(manager, beta, csv_for("UC_BETA", "b"), "beta.csv")
    result = manager.create_export([beta_dataset["dataset_id"], alpha_dataset["dataset_id"]])
    path = Path(result["zip_path"])
    assert path.is_file()
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        assert names == {
            "manifest.json", "README.md", "AI_ANALYSIS_GUIDE.md", "data_dictionary.csv",
            "coverage_report.json", "checksums.sha256", "channels.csv", "videos.csv",
            "missing_data.csv", "daily_metrics.csv", "source_api_index.json",
        }
        manifest = json.loads(archive.read("manifest.json"))
        manager.contracts.validate("export_manifest", manifest)
        assert {item["dataset_id"] for item in manifest["source_datasets"]} == {
            alpha_dataset["dataset_id"], beta_dataset["dataset_id"],
        }
        checksum_lines = archive.read("checksums.sha256").decode().splitlines()
        for line in checksum_lines:
            expected, filename = line.split("  ", 1)
            assert hashlib.sha256(archive.read(filename)).hexdigest() == expected
        assert b"OBSERVED_EVIDENCE" in archive.read("AI_ANALYSIS_GUIDE.md")
        assert b"automatic Research writeback" in archive.read("AI_ANALYSIS_GUIDE.md")
        assert archive.read("channels.csv").count(b"\n") == 3
        for name in archive.namelist():
            assert not Path(name).is_absolute()
            assert ".." not in Path(name).parts
            assert "\\" not in name
        assert b":\\" not in archive.read("manifest.json")


def test_export_retry_is_stable_and_archive_request_does_not_mutate_dataset(tmp_path: Path) -> None:
    manager = service(tmp_path)
    owned = channel(manager)
    dataset = import_dataset(manager, owned, csv_for("UC_ALPHA"))
    first = manager.create_export([dataset["dataset_id"]])
    zip_path = Path(first["zip_path"])
    zip_before = (zip_path.read_bytes(), zip_path.stat().st_mtime_ns)
    dataset_dir = manager.root / "datasets" / dataset["dataset_id"].replace(":", "_")
    dataset_before = tree_digest(dataset_dir)
    retry = manager.create_export([dataset["dataset_id"]])
    archive = manager.request_archive(dataset["dataset_id"], "Owner requested retention review")
    assert retry["deduplicated"] is True
    assert (zip_path.read_bytes(), zip_path.stat().st_mtime_ns) == zip_before
    assert archive["status"] == "REQUESTED"
    assert tree_digest(dataset_dir) == dataset_before
    assert manager.dataset_detail(dataset["dataset_id"])["manifest"]["data_status"] == "ACTIVE"
    assert manager.list_datasets(management_status="ACTIVE") == []
    assert manager.list_datasets(management_status="ARCHIVE_REQUESTED")[0]["dataset_id"] == dataset["dataset_id"]


def test_export_zip_is_deterministic_with_fixed_clock(tmp_path: Path) -> None:
    payloads: list[bytes] = []
    for root_name in ("first", "second"):
        manager = DataManagerService(tmp_path / root_name, now=lambda: NOW)
        owned = channel(manager)
        dataset = import_dataset(manager, owned, csv_for("UC_ALPHA"))
        export = manager.create_export([dataset["dataset_id"]])
        payloads.append(Path(export["zip_path"]).read_bytes())
    assert payloads[0] == payloads[1]


def test_failed_export_publication_leaves_no_partial_canonical_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = service(tmp_path)
    owned = channel(manager)
    dataset = import_dataset(manager, owned, csv_for("UC_ALPHA"))
    original_replace = __import__("os").replace

    def fail_export_directory_replace(source, destination):
        if Path(destination).parent == manager.root / "exports":
            raise OSError("simulated export publication failure")
        return original_replace(source, destination)

    monkeypatch.setattr("youtube_learning_system.data_manager.service.os.replace", fail_export_directory_replace)
    with pytest.raises(OSError, match="export publication failure"):
        manager.create_export([dataset["dataset_id"]])
    assert not any((manager.root / "exports").glob("owned_channel_data_pack_*"))
    assert not any((manager.root / "exports").glob(".*"))


def test_portable_csv_row_count_preserves_embedded_newlines() -> None:
    payload = 'video_id,description\nv1,"line one\nline two"\nv2,plain\n'.encode()
    assert portable_row_count("videos.csv", payload) == 2


def test_portable_csv_row_count_preserves_commas_and_escaped_quotes() -> None:
    payload = 'video_id,title\nv1,"A, ""quoted"" title"\n'.encode()
    assert portable_row_count("videos.csv", payload) == 1


def test_portable_csv_row_count_preserves_unicode() -> None:
    payload = "video_id,title\nv1,Lịch sử Việt Nam\nv2,日本語\n".encode()
    assert portable_row_count("videos.csv", payload) == 2


def test_portable_csv_header_only_has_zero_data_rows() -> None:
    assert portable_row_count("empty.csv", b"video_id,title\n") == 0


def test_malformed_csv_fails_before_export_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = service(tmp_path)
    owned = channel(manager)
    dataset = import_dataset(manager, owned, csv_for("UC_ALPHA"))
    monkeypatch.setattr(
        manager,
        "_export_members",
        lambda _: {"videos.csv": b'video_id,title\nv1,"unterminated\n'},
    )

    with pytest.raises(ValueError, match="malformed CSV export member"):
        manager.create_export([dataset["dataset_id"]])

    assert not (manager.root / "exports").exists()


def test_portable_jsonl_counts_nonempty_object_records() -> None:
    payload = b'{"id":1}\n\n  {"id":2,"value":"ok"}  \n'
    assert portable_row_count("events.jsonl", payload) == 2
    with pytest.raises(ValueError, match="malformed JSONL export member"):
        portable_row_count("events.jsonl", b'{"id":1}\n[]\n')


def test_videos_descriptor_matches_parsed_csv_records(tmp_path: Path) -> None:
    manager = service(tmp_path)
    owned = channel(manager)
    dataset = import_dataset(manager, owned, csv_for("UC_ALPHA"))
    rows = [
        {"video_id": f"v{index}", "description": f"line {index}\ncontinued"}
        for index in range(16)
    ]
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(
        stream,
        fieldnames=["video_id", "description"],
        lineterminator="\n",
    )
    writer.writeheader()
    writer.writerows(rows)
    payload = stream.getvalue().encode()
    descriptor = manager._descriptor("videos.csv", payload, [dataset])

    assert descriptor["row_count"] == 16
    assert sum(1 for _ in csv.DictReader(io.StringIO(payload.decode()))) == 16


def test_manual_collection_job_is_listed_and_links_to_dataset(tmp_path: Path) -> None:
    manager = service(tmp_path)
    owned = channel(manager)
    dataset = import_dataset(manager, owned, csv_for("UC_ALPHA"))

    jobs = manager.list_collection_jobs()

    assert len(jobs) == 1
    assert jobs[0]["channel"]["display_name"] == "Alpha"
    assert jobs[0]["collection_type"] == "MANUAL_IMPORT"
    assert jobs[0]["status"] == "COMPLETED"
    assert jobs[0]["result_dataset"] == {
        "dataset_id": dataset["dataset_id"],
        "exists": True,
    }
    assert jobs[0]["technical_job_id"].startswith("manual_collection_job:")
    assert jobs[0]["request_count"] == 0
    assert jobs[0]["retry_count"] == 0


def test_missing_result_dataset_link_is_safe(tmp_path: Path) -> None:
    manager = service(tmp_path)
    owned = channel(manager)
    dataset = import_dataset(manager, owned, csv_for("UC_ALPHA"))
    dataset_dir = manager.root / "datasets" / dataset["dataset_id"].replace(":", "_")
    job_path = dataset_dir / "collection_job.json"
    job = json.loads(job_path.read_text(encoding="utf-8"))
    job["result_dataset_ids"] = ["owned_dataset:missing"]
    job_path.write_text(json.dumps(job), encoding="utf-8")

    listed = manager.list_collection_jobs()[0]

    assert listed["result_dataset"] == {
        "dataset_id": "owned_dataset:missing",
        "exists": False,
    }
    serialized = json.dumps(listed)
    assert str(manager.root) not in serialized
    assert "credential" not in serialized.casefold()
