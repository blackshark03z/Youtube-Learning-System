from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from youtube_learning_system.ai import DisabledProvider, MockProvider, validate_ai_proposal
from youtube_learning_system.analytics import import_snapshot
from youtube_learning_system.briefs import build_brief_manifest
from youtube_learning_system.common import canonical_json, reject_secret_fields, validate_portable_path
from youtube_learning_system.diagnosis import diagnose
from youtube_learning_system.experiments import approve_in_review, create_review, reject_in_review, validate_review
from youtube_learning_system.identity import import_research_identity, validate_identity_match
from youtube_learning_system.learnings import approve_learning, reject_learning
from youtube_learning_system.metrics import normalize_metrics, snapshot_delta
from youtube_learning_system.schemas import SchemaRegistry, validate
from youtube_learning_system.storage import read_json, write_json
from youtube_learning_system.sufficiency import assess_sufficiency


ROOT = Path(__file__).resolve().parents[1]


def _normalized(snapshot: dict) -> dict:
    return normalize_metrics(copy.deepcopy(snapshot))


def _review(tmp_path: Path, identity_file: Path, analytics_file: Path) -> Path:
    output = tmp_path / "review"
    create_review(identity_file, analytics_file, output)
    return output


def _proposal(scope: str = "CHANNEL", experiments: list[str] | None = None) -> dict:
    return {
        "schema_name": "learning_proposal", "schema_version": "1.0.0", "learning_id": f"learning_{scope.lower()}",
        "scope": scope, "channel_id": "channel_fixture_001" if scope == "CHANNEL" else None, "portfolio_id": "portfolio_fixture",
        "statement": "Test one variable before generalizing.", "evidence_summary": "Fixture evidence.", "confidence": "MEDIUM",
        "source_video_ids": ["video_fixture_001"], "source_experiment_ids": experiments or ["experiment_001"],
        "applicability": "Avoid broad generalization.", "contradicting_evidence": [], "status": "PROPOSED", "operator_reason": None,
        "created_at": "2026-07-18T00:00:00Z",
    }


def test_01_json_import(analytics_file: Path) -> None:
    assert import_snapshot(analytics_file)["snapshot_id"] == "snapshot_fixture_001"


def test_02_csv_import() -> None:
    result = import_snapshot(ROOT / "examples/fixtures/sample_snapshot.csv")
    assert result["observed_metrics"]["views"] == 100
    assert result["provenance"][0]["source"] == "fixture CSV"


def test_03_missing_metrics_remain_visible(snapshot: dict) -> None:
    snapshot["missing_fields"] = ["average_percentage_viewed"]
    assert "average_percentage_viewed" in _normalized(snapshot)["missing_fields"]


def test_04_approximate_metric_flag(snapshot: dict) -> None:
    snapshot["approximate_fields"] = ["impressions"]
    assert _normalized(snapshot)["approximate_fields"] == ["impressions"]


def test_05_raw_and_derived_are_separate(snapshot: dict) -> None:
    result = _normalized(snapshot)
    assert "ctr" in result["observed_metrics"] and "ctr_calculated" in result["derived_metrics"]


def test_06_ctr_validation(snapshot: dict) -> None:
    result = _normalized(snapshot)
    assert result["derived_metrics"]["ctr_calculated"] == 10
    assert result["derived_metrics"]["validation_warnings"]


def test_07_retention_checkpoints(snapshot: dict) -> None:
    assert _normalized(snapshot)["derived_metrics"]["retention_checkpoints"]["30"] == 60


def test_08_retention_drop(snapshot: dict) -> None:
    assert _normalized(snapshot)["derived_metrics"]["retention_drops"]["15_to_30"] == 20


def test_09_traffic_share(snapshot: dict) -> None:
    assert _normalized(snapshot)["derived_metrics"]["traffic_source_shares"] == {"browse": 0.7, "search": 0.3}


def test_10_snapshot_delta(snapshot: dict) -> None:
    previous = {"impressions": 1000, "views": 100}
    assert snapshot_delta(snapshot["observed_metrics"], previous)["views"] == 100


def test_11_insufficient_data(snapshot: dict) -> None:
    snapshot["observed_metrics"] = {"views": 2}
    assert assess_sufficiency(_normalized(snapshot), "EARLY")["classification"] == "INSUFFICIENT"


def test_12_early_directional(snapshot: dict) -> None:
    snapshot["observed_metrics"] = {"views": 25}
    assert assess_sufficiency(_normalized(snapshot), "EARLY")["classification"] == "EARLY_DIRECTIONAL"


def test_13_package_sufficient(snapshot: dict) -> None:
    snapshot["observed_metrics"] = {"views": 29, "impressions": 1700, "ctr": 1.2}
    assert assess_sufficiency(_normalized(snapshot), "MANUAL")["classification"] == "SUFFICIENT_FOR_PACKAGE"


def test_14_opening_sufficient(snapshot: dict) -> None:
    result = assess_sufficiency(_normalized(snapshot), "T24H")
    assert result["classification"] == "SUFFICIENT_FOR_OPENING"


def test_15_diagnosis_schema(snapshot: dict) -> None:
    normalized = _normalized(snapshot); sufficiency = assess_sufficiency(normalized, "T24H")
    assert diagnose(normalized, sufficiency, {})["schema_name"] == "diagnosis_proposal"


def test_16_supporting_evidence_required(snapshot: dict) -> None:
    normalized = _normalized(snapshot); value = diagnose(normalized, assess_sufficiency(normalized, "T24H"), {})
    value["supporting_evidence"] = []
    with pytest.raises(ValueError): validate("diagnosis_proposal", value)


def test_17_contradicting_evidence_supported(snapshot: dict) -> None:
    normalized = _normalized(snapshot); value = diagnose(normalized, assess_sufficiency(normalized, "T24H"), {})
    assert isinstance(value["contradicting_evidence"], list)


def test_18_alternative_explanations_required(snapshot: dict) -> None:
    normalized = _normalized(snapshot); value = diagnose(normalized, assess_sufficiency(normalized, "T24H"), {})
    assert value["alternative_explanations"]


def test_19_ai_mock_valid_response() -> None:
    response = read_json(ROOT / "examples/fixtures/mock_ai_response.json")
    assert MockProvider(response).propose({})["diagnosis"]["source"] == "AI_MOCK"


def test_20_ai_malformed_response() -> None:
    with pytest.raises((KeyError, ValueError)): validate_ai_proposal({"bad": True})


def test_21_ai_disabled_mode() -> None:
    with pytest.raises(RuntimeError, match="disabled"): DisabledProvider().propose({})


def test_22_ai_cannot_approve() -> None:
    response = read_json(ROOT / "examples/fixtures/mock_ai_response.json")
    response["learning_proposals"][0]["status"] = "APPROVED"
    with pytest.raises(ValueError): validate_ai_proposal(response)


def test_23_learning_proposed() -> None:
    assert validate("learning_proposal", _proposal())["status"] == "PROPOSED"


def test_24_learning_approved() -> None:
    approved = approve_learning(_proposal(), operator_reason="Approved test", approved_at="2026-07-18T01:00:00Z")
    assert approved["status"] == "APPROVED"


def test_25_learning_rejected() -> None:
    assert reject_learning(_proposal(), operator_reason="Not supported")["status"] == "REJECTED"


def test_26_channel_scope() -> None:
    approved = approve_learning(_proposal(), operator_reason="Channel only", approved_at="2026-07-18T01:00:00Z")
    assert approved["scope"] == "CHANNEL" and approved["channel_id"]


def test_27_portfolio_promotion_requires_approval() -> None:
    with pytest.raises(ValueError, match="explicit"): approve_learning(_proposal("PORTFOLIO", ["exp1", "exp2"]), operator_reason="Promote", approved_at="2026-07-18T01:00:00Z")


def test_28_experiment_identity(tmp_path: Path, identity_file: Path, analytics_file: Path) -> None:
    experiment = read_json(_review(tmp_path, identity_file, analytics_file) / "experiment_record.json")
    assert experiment["content_project_id"] == "project_fixture_001" and experiment["video_id"] == "video_fixture_001"


def test_29_research_identity_import(identity_file: Path) -> None:
    identity = import_research_identity(identity_file)
    assert identity["publishing_package_source"] == "publishing_package.md"


def test_30_package_version_identity(identity_file: Path) -> None:
    assert import_research_identity(identity_file)["package_version"] == "1.2.3"


def test_31_mixed_project_rejection(identity_file: Path, snapshot: dict) -> None:
    snapshot["channel_id"] = "other_channel"
    with pytest.raises(ValueError, match="mixed"): validate_identity_match(import_research_identity(identity_file), snapshot)


def test_32_stable_serialization(snapshot: dict) -> None:
    assert canonical_json(snapshot) == canonical_json(json.loads(canonical_json(snapshot)))


def test_33_utf8(tmp_path: Path) -> None:
    path = write_json(tmp_path / "utf8.json", {"title": "De tai lich su"})
    assert path.read_text(encoding="utf-8").startswith("{")


def test_34_windows_relative_path() -> None:
    assert validate_portable_path("reviews\\experiment.json") == "reviews/experiment.json"


def test_35_posix_relative_path() -> None:
    assert validate_portable_path("reviews/experiment.json") == "reviews/experiment.json"


def test_36_secret_rejection() -> None:
    with pytest.raises(ValueError, match="secret"): reject_secret_fields({"client_secret": "forbidden"})


def test_37_performance_review_output(tmp_path: Path, identity_file: Path, analytics_file: Path) -> None:
    output = _review(tmp_path, identity_file, analytics_file)
    assert "# Performance Review" in (output / "performance_review.md").read_text(encoding="utf-8")


def test_38_experiment_record_output(tmp_path: Path, identity_file: Path, analytics_file: Path) -> None:
    assert read_json(_review(tmp_path, identity_file, analytics_file) / "experiment_record.json")["operator_decision"]["status"] == "PENDING"


def test_39_channel_learning_output_and_approval(tmp_path: Path, identity_file: Path, analytics_file: Path) -> None:
    output = _review(tmp_path, identity_file, analytics_file); experiment = read_json(output / "experiment_record.json")
    approve_in_review(output, experiment["learning_proposals"][0]["learning_id"], "Approve channel test", "2026-07-18T02:00:00Z")
    assert len(read_json(output / "channel_learnings.json")) == 1


def test_40_portfolio_learning_output(tmp_path: Path, identity_file: Path, analytics_file: Path) -> None:
    output = _review(tmp_path, identity_file, analytics_file)
    assert read_json(output / "portfolio_learnings.json") == []


def test_41_next_research_brief_output(tmp_path: Path, identity_file: Path, analytics_file: Path) -> None:
    output = _review(tmp_path, identity_file, analytics_file)
    assert "does not select PRODUCE" in (output / "next_research_brief.md").read_text(encoding="utf-8")


def test_42_deterministic_fixture(tmp_path: Path, identity_file: Path, analytics_file: Path) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    create_review(identity_file, analytics_file, first); create_review(identity_file, analytics_file, second)
    for name in ("performance_review.md", "experiment_record.json", "channel_learnings.json", "portfolio_learnings.json", "next_research_brief.md"):
        assert (first / name).read_bytes() == (second / name).read_bytes()


def test_43_mist_of_ages_real_data_fixture(tmp_path: Path) -> None:
    source = ROOT / "examples/mist_of_ages"; output = tmp_path / "mist"
    create_review(source / "production_handoff.json", source / "analytics_snapshot.json", output)
    experiment = read_json(output / "experiment_record.json")
    assert experiment["data_sufficiency"]["classification"] == "SUFFICIENT_FOR_PACKAGE"
    assert experiment["diagnosis_proposal"]["category"] in {"PACKAGE_PROBLEM", "MIXED_OR_UNCLEAR"}
    assert "youtube_video_id" in experiment["missing_fields"]


def test_44_research_system_unmodified() -> None:
    repository = ROOT.parent / "research_system"
    if not repository.exists(): pytest.skip("canonical Research System sibling unavailable")
    head = subprocess.run(["git", "-c", "safe.directory=*", "rev-parse", "HEAD"], cwd=repository, capture_output=True, text=True, check=True).stdout.strip()
    status = subprocess.run(["git", "-c", "safe.directory=*", "status", "--short"], cwd=repository, capture_output=True, text=True, check=True).stdout.strip()
    assert head == "bade0bc8e54e53e70162737be0d12c97f6e5e4db" and status == ""


def test_45_no_youtube_auto_invocation() -> None:
    workflow = (ROOT / "src/youtube_learning_system/experiments/workflow.py").read_text(encoding="utf-8").casefold()
    assert "youtube_auto" not in workflow and "subprocess" not in workflow


def test_schema_catalog_has_eight_frozen_schemas() -> None:
    registry = SchemaRegistry(ROOT)
    assert len(registry.records) == 8 and all(item["version"] == "1.0.0" for item in registry.records.values())


def test_operator_rejection_updates_review(tmp_path: Path, identity_file: Path, analytics_file: Path) -> None:
    output = _review(tmp_path, identity_file, analytics_file); experiment = read_json(output / "experiment_record.json")
    reject_in_review(output, experiment["learning_proposals"][0]["learning_id"], "Reject proposal", "2026-07-18T02:00:00Z")
    assert read_json(output / "experiment_record.json")["operator_decision"]["status"] == "REJECTED"


def test_review_validation_requires_all_five_outputs(tmp_path: Path, identity_file: Path, analytics_file: Path) -> None:
    output = _review(tmp_path, identity_file, analytics_file)
    (output / "next_research_brief.md").unlink()
    with pytest.raises(ValueError, match="missing"): validate_review(output)
