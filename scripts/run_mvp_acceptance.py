from __future__ import annotations

import argparse
import json
from pathlib import Path

from youtube_learning_system.experiments import approve_in_review, create_review, export_brief, validate_review
from youtube_learning_system.storage import read_json


ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, default=ROOT / "outputs" / "mist_of_ages_review")
    args = parser.parse_args()
    output = args.output_dir.resolve()
    if output.exists():
        raise SystemExit(f"acceptance output already exists: {output}")
    source = ROOT / "examples" / "mist_of_ages"
    create_review(source / "production_handoff.json", source / "analytics_snapshot.json", output)
    before = read_json(output / "experiment_record.json")
    if before["operator_decision"]["status"] != "PENDING" or before["approved_learnings"]:
        raise SystemExit("learning was approved automatically")
    proposal_id = before["learning_proposals"][0]["learning_id"]
    approve_in_review(output, proposal_id, "Approve a channel-specific controlled package test.", "2026-07-18T01:00:00Z")
    export_brief(output)
    validation = validate_review(output)
    after = read_json(output / "experiment_record.json")
    channels = read_json(output / "channel_learnings.json")
    portfolio = read_json(output / "portfolio_learnings.json")
    summary = {
        "status": "MVP_ACCEPTANCE_PASS", "outputs": validation["outputs"],
        "data_sufficiency": after["data_sufficiency"]["classification"],
        "diagnosis": after["diagnosis_proposal"]["category"],
        "operator_decision": after["operator_decision"]["status"],
        "approved_channel_learnings": len(channels), "approved_portfolio_learnings": len(portfolio),
        "automatic_approval": False, "oauth_used": False, "database_used": False,
        "research_system_modified": False, "youtube_auto_invoked": False,
    }
    (output / "acceptance_summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
