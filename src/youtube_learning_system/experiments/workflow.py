from __future__ import annotations

from pathlib import Path
from typing import Any

from ..ai import MockProvider
from ..analytics import import_snapshot
from ..briefs import build_brief_manifest, render_brief
from ..common import stable_id
from ..diagnosis import diagnose
from ..identity import import_research_identity, validate_identity_match
from ..learnings import approve_learning, reject_learning
from ..metrics import normalize_metrics
from ..schemas import validate
from ..storage import read_json, write_json, write_text
from ..sufficiency import assess_sufficiency


OUTPUT_NAMES = ("performance_review.md", "experiment_record.json", "channel_learnings.json", "portfolio_learnings.json", "next_research_brief.md")


def _default_learning(identity: dict[str, Any], diagnosis: dict[str, Any], experiment_id: str, video_id: str, created_at: str) -> dict[str, Any]:
    statement = {
        "PACKAGE_PROBLEM": "Avoid repeating the current package abstraction without a controlled demand-anchor test.",
        "OPENING_PROBLEM": "Avoid repeating the current opening pattern without a controlled promise-delivery test.",
        "CONTENT_PROBLEM": "Test a clearer content structure before reusing the current pacing pattern.",
        "DISTRIBUTION_OR_TECHNICAL_PROBLEM": "Resolve reported distribution or technical constraints before creative attribution.",
        "INSUFFICIENT_DATA": "Collect more comparable evidence before generalizing from this video.",
    }.get(diagnosis["category"], "Treat the current result as ambiguous and change only one variable in the next experiment.")
    proposal = {
        "schema_name": "learning_proposal", "schema_version": "1.0.0",
        "learning_id": stable_id("learning", experiment_id, diagnosis["category"]),
        "scope": "CHANNEL", "channel_id": identity["channel_id"], "portfolio_id": identity["portfolio_id"],
        "statement": statement, "evidence_summary": " ".join(diagnosis["supporting_evidence"]),
        "confidence": diagnosis["confidence"], "source_video_ids": [video_id], "source_experiment_ids": [experiment_id],
        "applicability": "Avoid exact repetition; run a controlled channel-specific test.",
        "contradicting_evidence": list(diagnosis["contradicting_evidence"]), "status": "PROPOSED",
        "operator_reason": None, "created_at": created_at,
    }
    return validate("learning_proposal", proposal)


def _render_review(experiment: dict[str, Any]) -> str:
    diagnosis = experiment["diagnosis_proposal"]
    observed = experiment["observed_metrics"]
    def bullets(values: list[str]) -> str:
        return "\n".join(f"- {item}" for item in values) if values else "- None recorded."
    metrics = "\n".join(f"- {key}: {value}" for key, value in sorted(observed.items()) if key not in {"retention_checkpoints", "traffic_sources", "device_types", "countries"})
    retention = [f"{key}: {value}" for key, value in observed.get("retention_checkpoints", {}).items()]
    traffic = [f"{key}: {value}" for key, value in observed.get("traffic_sources", {}).items()]
    learnings = [item["statement"] for item in experiment["learning_proposals"]]
    decision = experiment["operator_decision"]
    return f"""# Performance Review

## Video And Package Identity

- Video ID: `{experiment['video_id']}`
- Channel ID: `{experiment['channel_id']}`
- Content project: `{experiment['content_project_id']}`
- Topic candidate: `{experiment['topic_candidate_id']}`
- Package: `{experiment['package_id']}` version `{experiment['package_version']}`
- Title used: {experiment['title_used']}

## Snapshot Coverage

{bullets(experiment['snapshot_ids'])}

## Data Sufficiency

`{experiment['data_sufficiency']['classification']}`

## Key Observed Metrics

{metrics}

## Retention Observations

{bullets(retention)}

## Traffic Source Observations

{bullets(traffic)}

## Primary Diagnosis

`{diagnosis['category']}` at `{diagnosis['confidence']}` confidence. This is a proposal, not observed fact.

## Supporting Evidence

{bullets(diagnosis['supporting_evidence'])}

## Contradicting Evidence

{bullets(diagnosis['contradicting_evidence'])}

## Alternative Explanations

{bullets(diagnosis['alternative_explanations'])}

## Missing Evidence

{bullets(diagnosis['missing_evidence'])}

## Proposed Learnings

{bullets(learnings)}

## Operator Decision

`{decision['status']}`. {decision.get('reason') or 'No operator reason yet.'}

## Next Experiment

{experiment['next_test']}
"""


def _write_review(output: Path, experiment: dict[str, Any], channels: list[dict[str, Any]], portfolio: list[dict[str, Any]]) -> list[Path]:
    brief = build_brief_manifest(experiment, channels, portfolio)
    experiment["next_research_brief_manifest"] = brief
    validate("data_sufficiency_result", experiment["data_sufficiency"])
    validate("diagnosis_proposal", experiment["diagnosis_proposal"])
    for proposal in experiment["learning_proposals"]:
        validate("learning_proposal", proposal)
    validate("experiment_record", experiment)
    return [
        write_text(output / "performance_review.md", _render_review(experiment)),
        write_json(output / "experiment_record.json", experiment),
        write_json(output / "channel_learnings.json", channels),
        write_json(output / "portfolio_learnings.json", portfolio),
        write_text(output / "next_research_brief.md", render_brief(brief, channels, portfolio)),
    ]


def create_review(identity_path: Path | str, analytics_path: Path | str, output_dir: Path | str, *, publishing_package_path: Path | str | None = None, mock_ai_path: Path | str | None = None, rules: dict[str, Any] | None = None) -> list[Path]:
    identity = import_research_identity(identity_path, publishing_package_path)
    snapshot = import_snapshot(analytics_path)
    validate_identity_match(identity, snapshot)
    normalized = normalize_metrics(snapshot)
    sufficiency = assess_sufficiency(normalized, snapshot["window_label"], rules)
    deterministic = diagnose(normalized, sufficiency, identity)
    experiment_id = stable_id("experiment", identity["content_project_id"], snapshot["video_id"], snapshot["snapshot_id"])
    proposals = [_default_learning(identity, deterministic, experiment_id, snapshot["video_id"], snapshot["captured_at"])]
    diagnosis, next_test = deterministic, deterministic["recommended_next_test"]
    if mock_ai_path:
        ai = MockProvider(read_json(mock_ai_path)).propose({"normalized": normalized, "identity": identity, "sufficiency": sufficiency, "deterministic_diagnosis": deterministic})
        diagnosis, proposals = ai["diagnosis"], ai["learning_proposals"]
        next_test = ai["next_experiment"] or diagnosis["recommended_next_test"]
    experiment = {
        "schema_name": "experiment_record", "schema_version": "1.0.0",
        "experiment_id": experiment_id, "portfolio_id": identity["portfolio_id"], "channel_id": identity["channel_id"],
        "video_id": snapshot["video_id"], "content_project_id": identity["content_project_id"], "topic_candidate_id": identity["topic_candidate_id"],
        "package_id": identity["package_id"], "package_version": identity["package_version"], "workflow_version": identity["workflow_version"],
        "domain_profile": identity["domain_profile"], "title_used": identity["title_used"], "thumbnail_package_version": identity["thumbnail_package_version"],
        "production_handoff_source": identity["production_handoff_source"], "publishing_package_source": identity["publishing_package_source"],
        "snapshot_ids": [snapshot["snapshot_id"]], "observed_metrics": normalized["observed_metrics"], "derived_metrics": normalized["derived_metrics"],
        "missing_fields": normalized["missing_fields"], "approximate_fields": normalized["approximate_fields"], "data_sufficiency": sufficiency,
        "diagnosis_proposal": diagnosis, "learning_proposals": proposals,
        "operator_decision": {"status": "PENDING", "reason": None, "decided_at": None}, "approved_learnings": [],
        "next_test": next_test, "next_research_brief_manifest": {}, "provenance": normalized["provenance"],
        "created_at": snapshot["captured_at"], "updated_at": snapshot["captured_at"],
    }
    return _write_review(Path(output_dir), experiment, [], [])


def _load_review(output: Path) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    return read_json(output / "experiment_record.json"), read_json(output / "channel_learnings.json"), read_json(output / "portfolio_learnings.json")


def approve_in_review(output_dir: Path | str, learning_id: str, reason: str, approved_at: str, *, portfolio_promotion: bool = False, strong_rationale: str | None = None) -> list[Path]:
    output = Path(output_dir); experiment, channels, portfolio = _load_review(output)
    proposal = next((item for item in experiment["learning_proposals"] if item["learning_id"] == learning_id), None)
    if not proposal:
        raise ValueError("learning proposal not found")
    approved = approve_learning(proposal, operator_reason=reason, approved_at=approved_at, portfolio_promotion=portfolio_promotion, strong_rationale=strong_rationale)
    target = portfolio if approved["scope"] == "PORTFOLIO" else channels
    target[:] = [item for item in target if item["learning_id"] != approved["learning_id"]] + [approved]
    proposal["status"] = "SUPERSEDED"
    experiment["approved_learnings"] = list(dict.fromkeys([*experiment["approved_learnings"], approved["learning_id"]]))
    experiment["operator_decision"] = {"status": "APPROVED", "reason": reason, "decided_at": approved_at}
    experiment["updated_at"] = approved_at
    return _write_review(output, experiment, channels, portfolio)


def reject_in_review(output_dir: Path | str, learning_id: str, reason: str, decided_at: str) -> list[Path]:
    output = Path(output_dir); experiment, channels, portfolio = _load_review(output)
    index = next((i for i, item in enumerate(experiment["learning_proposals"]) if item["learning_id"] == learning_id), None)
    if index is None:
        raise ValueError("learning proposal not found")
    experiment["learning_proposals"][index] = reject_learning(experiment["learning_proposals"][index], operator_reason=reason)
    experiment["operator_decision"] = {"status": "REJECTED", "reason": reason, "decided_at": decided_at}
    experiment["updated_at"] = decided_at
    return _write_review(output, experiment, channels, portfolio)


def export_brief(output_dir: Path | str) -> Path:
    output = Path(output_dir); experiment, channels, portfolio = _load_review(output)
    brief = build_brief_manifest(experiment, channels, portfolio)
    experiment["next_research_brief_manifest"] = brief
    write_json(output / "experiment_record.json", experiment)
    return write_text(output / "next_research_brief.md", render_brief(brief, channels, portfolio))


def validate_review(output_dir: Path | str) -> dict[str, Any]:
    output = Path(output_dir)
    missing = [name for name in OUTPUT_NAMES if not (output / name).is_file()]
    if missing:
        raise ValueError("missing review outputs: " + ", ".join(missing))
    experiment, channels, portfolio = _load_review(output)
    validate("experiment_record", experiment)
    validate("data_sufficiency_result", experiment["data_sufficiency"])
    validate("diagnosis_proposal", experiment["diagnosis_proposal"])
    validate("next_research_brief_manifest", experiment["next_research_brief_manifest"])
    for proposal in experiment["learning_proposals"]:
        validate("learning_proposal", proposal)
    for item in channels + portfolio:
        validate("approved_learning", item)
    return {"status": "VALID", "outputs": len(OUTPUT_NAMES), "approved_channel_learnings": len(channels), "approved_portfolio_learnings": len(portfolio)}
