from __future__ import annotations

from typing import Any

from ..common import stable_id
from ..schemas import validate


def build_brief_manifest(experiment: dict[str, Any], channel_learnings: list[dict[str, Any]], portfolio_learnings: list[dict[str, Any]]) -> dict[str, Any]:
    diagnosis = experiment["diagnosis_proposal"]
    approved_channel = [item for item in channel_learnings if item["status"] == "APPROVED" and item.get("channel_id") == experiment["channel_id"]]
    approved_portfolio = [item for item in portfolio_learnings if item["status"] == "APPROVED" and item["portfolio_id"] == experiment["portfolio_id"]]
    manifest = {
        "schema_name": "next_research_brief_manifest", "schema_version": "1.0.0",
        "brief_id": stable_id("brief", experiment["experiment_id"], len(approved_channel), len(approved_portfolio)),
        "experiment_id": experiment["experiment_id"], "channel_id": experiment["channel_id"],
        "portfolio_id": experiment["portfolio_id"], "domain_profile": experiment["domain_profile"],
        "previous_experiment_summary": f"{diagnosis['category']} at {diagnosis['confidence']} confidence from {len(experiment['snapshot_ids'])} snapshot(s).",
        "approved_channel_learning_ids": [item["learning_id"] for item in approved_channel],
        "approved_portfolio_learning_ids": [item["learning_id"] for item in approved_portfolio],
        "avoid_guidance": [item["statement"] for item in approved_channel + approved_portfolio if "avoid" in item["applicability"].casefold()],
        "repeat_guidance": [item["statement"] for item in approved_channel + approved_portfolio if "repeat" in item["applicability"].casefold()],
        "next_hypothesis": experiment["next_test"],
        "research_questions": list(diagnosis["alternative_explanations"]),
        "market_topic_constraints": ["Do not auto-select PRODUCE; return evidence for operator decision."],
        "package_constraints": [item["statement"] for item in approved_channel + approved_portfolio if diagnosis["category"] == "PACKAGE_PROBLEM"],
        "opening_constraints": [item["statement"] for item in approved_channel + approved_portfolio if diagnosis["category"] == "OPENING_PROBLEM"],
        "evidence_still_needed": list(diagnosis["missing_evidence"]),
        "created_at": experiment["updated_at"],
    }
    return validate("next_research_brief_manifest", manifest)


def render_brief(manifest: dict[str, Any], channel_learnings: list[dict[str, Any]], portfolio_learnings: list[dict[str, Any]]) -> str:
    by_id = {item["learning_id"]: item for item in channel_learnings + portfolio_learnings}
    channel = [by_id[item]["statement"] for item in manifest["approved_channel_learning_ids"]]
    portfolio = [by_id[item]["statement"] for item in manifest["approved_portfolio_learning_ids"]]
    def bullets(values: list[str]) -> str:
        return "\n".join(f"- {item}" for item in values) if values else "- None approved."
    return f"""# Next Research Brief

## Identity

- Channel ID: `{manifest['channel_id']}`
- Portfolio ID: `{manifest['portfolio_id']}`
- Domain profile: `{manifest['domain_profile']}`
- Source experiment: `{manifest['experiment_id']}`

## Previous Experiment

{manifest['previous_experiment_summary']}

## Approved Channel Learnings

{bullets(channel)}

## Approved Portfolio Learnings

{bullets(portfolio)}

## Avoid Guidance

{bullets(manifest['avoid_guidance'])}

## Repeat Guidance

{bullets(manifest['repeat_guidance'])}

## Next Hypothesis

{manifest['next_hypothesis']}

## Research Questions

{bullets(manifest['research_questions'])}

## Market And Topic Constraints

{bullets(manifest['market_topic_constraints'])}

## Package Constraints

{bullets(manifest['package_constraints'])}

## Opening Constraints

{bullets(manifest['opening_constraints'])}

## Evidence Still Needed

{bullets(manifest['evidence_still_needed'])}

This brief does not select PRODUCE. The Research System operator retains topic-decision authority.
"""
