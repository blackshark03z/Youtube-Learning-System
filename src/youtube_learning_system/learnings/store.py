from __future__ import annotations

from copy import deepcopy
from typing import Any

from ..schemas import validate


def approve_learning(proposal: dict[str, Any], *, operator_reason: str, approved_at: str, portfolio_promotion: bool = False, strong_rationale: str | None = None) -> dict[str, Any]:
    validate("learning_proposal", proposal)
    if proposal["status"] != "PROPOSED":
        raise ValueError("only PROPOSED learning can be approved")
    if not operator_reason.strip():
        raise ValueError("operator reason is required")
    if proposal["scope"] == "PORTFOLIO":
        if not portfolio_promotion:
            raise ValueError("portfolio promotion requires explicit operator approval")
        experiments = set(proposal["source_experiment_ids"])
        if len(experiments) < 2 and not (strong_rationale or "").strip():
            raise ValueError("portfolio promotion requires multiple experiments or a documented strong rationale")
    approved = {
        "schema_name": "approved_learning", "schema_version": "1.0.0",
        "learning_id": proposal["learning_id"], "scope": proposal["scope"],
        "channel_id": proposal.get("channel_id"), "portfolio_id": proposal["portfolio_id"],
        "statement": proposal["statement"], "evidence_summary": proposal["evidence_summary"],
        "confidence": proposal["confidence"], "source_video_ids": list(proposal["source_video_ids"]),
        "source_experiment_ids": list(proposal["source_experiment_ids"]), "applicability": proposal["applicability"],
        "contradicting_evidence": list(proposal["contradicting_evidence"]), "status": "APPROVED",
        "operator_decision": "APPROVED", "operator_reason": operator_reason.strip(),
        "created_at": proposal["created_at"], "approved_at": approved_at,
        "strong_rationale": strong_rationale,
    }
    return validate("approved_learning", approved)


def reject_learning(proposal: dict[str, Any], *, operator_reason: str) -> dict[str, Any]:
    validate("learning_proposal", proposal)
    if proposal["status"] != "PROPOSED":
        raise ValueError("only PROPOSED learning can be rejected")
    if not operator_reason.strip():
        raise ValueError("operator reason is required")
    rejected = deepcopy(proposal)
    rejected["status"] = "REJECTED"
    rejected["operator_reason"] = operator_reason.strip()
    return validate("learning_proposal", rejected)
