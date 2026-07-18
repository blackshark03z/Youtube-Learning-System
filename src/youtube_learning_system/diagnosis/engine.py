from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..common import stable_id
from ..schemas import validate


@dataclass(frozen=True)
class DiagnosisRules:
    low_ctr_percent: float = 2.0
    acceptable_ctr_percent: float = 4.0
    steep_opening_drop_points: float = 20.0
    steep_later_drop_points: float = 25.0


def diagnose(normalized: dict[str, Any], sufficiency: dict[str, Any], identity: dict[str, Any], rules: DiagnosisRules | None = None) -> dict[str, Any]:
    policy = rules or DiagnosisRules()
    observed, derived = normalized["observed_metrics"], normalized["derived_metrics"]
    classification = sufficiency["classification"]
    evidence: list[str] = []
    contradictions: list[str] = []
    alternatives: list[str] = []
    category, confidence = "MIXED_OR_UNCLEAR", "LOW"
    issues = list(observed.get("technical_issues", [])) + list(observed.get("restrictions", []))
    ctr = observed.get("ctr")
    drops = derived.get("retention_drops", {})
    opening_drop = max((value for key, value in drops.items() if any(mark in key for mark in ("15", "30"))), default=0)
    later_drop = max((value for key, value in drops.items() if any(mark in key for mark in ("60", "120"))), default=0)
    if classification == "INSUFFICIENT":
        category, confidence = "INSUFFICIENT_DATA", "HIGH"
        evidence.append("Evidence does not meet configured directional sufficiency.")
        alternatives.append("Collect the next scheduled or manual snapshot before creative attribution.")
    elif issues:
        category, confidence = "DISTRIBUTION_OR_TECHNICAL_PROBLEM", "HIGH"
        evidence.append("Restrictions or technical issues are explicitly reported.")
        alternatives.append("Creative performance may still contribute after technical causes are isolated.")
    elif classification in {"SUFFICIENT_FOR_PACKAGE", "SUFFICIENT_FOR_OPENING", "SUFFICIENT_FOR_CONTENT", "SUFFICIENT_FOR_FINAL_REVIEW"} and ctr is not None and float(ctr) < policy.low_ctr_percent:
        category, confidence = "PACKAGE_PROBLEM", "MEDIUM"
        evidence.append(f"Supplied Studio CTR {float(ctr):.2f}% is below the configured channel review level.")
        if opening_drop:
            alternatives.append("Opening promise delivery may also contribute, but the current evidence level limits attribution.")
        alternatives.extend(["Traffic-source audience mismatch.", "Topic demand or channel-state limitation."])
    elif classification in {"SUFFICIENT_FOR_OPENING", "SUFFICIENT_FOR_CONTENT", "SUFFICIENT_FOR_FINAL_REVIEW"} and ctr is not None and float(ctr) >= policy.acceptable_ctr_percent and opening_drop >= policy.steep_opening_drop_points:
        category, confidence = "OPENING_PROBLEM", "MEDIUM"
        evidence.append("CTR is acceptable while supplied opening retention shows a steep drop.")
        alternatives.append("Traffic-source audience mismatch may exaggerate opening loss.")
    elif classification in {"SUFFICIENT_FOR_CONTENT", "SUFFICIENT_FOR_FINAL_REVIEW"} and later_drop >= policy.steep_later_drop_points:
        category, confidence = "CONTENT_PROBLEM", "MEDIUM"
        evidence.append("Later retention checkpoints show a material decline after the opening.")
        alternatives.append("Runtime or audience-source mix may influence later retention.")
    else:
        evidence.append("Available metrics do not isolate one bottleneck with configured confidence.")
        alternatives.extend(["Topic, package, distribution, and channel state remain plausible."])
    if ctr is not None and float(ctr) >= policy.acceptable_ctr_percent:
        contradictions.append("Supplied CTR does not support a clear package weakness.")
    if not issues:
        contradictions.append("No restriction or technical issue is reported.")
    missing = list(dict.fromkeys(sufficiency["missing_evidence"] + (["larger sample or later snapshot"] if classification in {"EARLY_DIRECTIONAL", "SUFFICIENT_FOR_PACKAGE"} else [])))
    proposal = {
        "schema_name": "diagnosis_proposal", "schema_version": "1.0.0",
        "diagnosis_id": stable_id("diagnosis", normalized["snapshot_id"], category),
        "category": category, "confidence": confidence, "supporting_evidence": evidence,
        "contradicting_evidence": contradictions, "missing_evidence": missing,
        "alternative_explanations": alternatives, "recommended_next_test": "Run one controlled next test that changes only the diagnosed surface and collect the next comparable snapshot.",
        "operator_status": "PROPOSED", "source": "DETERMINISTIC_RULES",
    }
    return validate("diagnosis_proposal", proposal)
