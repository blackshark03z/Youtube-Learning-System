from __future__ import annotations

from copy import deepcopy
from typing import Any

from ..common import stable_id
from ..schemas import validate


DEFAULT_RULES = {
    "early_min_views": 20,
    "package_min_impressions": 1000,
    "opening_min_views": 100,
    "content_min_views": 250,
    "final_min_views": 500,
}


def assess_sufficiency(normalized: dict[str, Any], window_label: str, rules: dict[str, Any] | None = None) -> dict[str, Any]:
    policy = {**DEFAULT_RULES, **(rules or {})}
    observed = normalized["observed_metrics"]
    views = float(observed.get("views", 0) or 0)
    impressions = float(observed.get("impressions", 0) or 0)
    retention = observed.get("retention_checkpoints", {})
    missing = list(normalized["missing_fields"])
    reasons: list[str] = []
    level = "INSUFFICIENT"
    if window_label == "FINAL" and views >= policy["final_min_views"] and observed.get("average_percentage_viewed") is not None:
        level = "SUFFICIENT_FOR_FINAL_REVIEW"; reasons.append("final window and final-review metrics available")
    elif views >= policy["content_min_views"] and observed.get("average_percentage_viewed") is not None and any(float(str(k).rstrip("s")) >= 60 for k in retention):
        level = "SUFFICIENT_FOR_CONTENT"; reasons.append("content-depth retention evidence available")
    elif views >= policy["opening_min_views"] and any(15 <= float(str(k).rstrip("s")) <= 30 for k in retention):
        level = "SUFFICIENT_FOR_OPENING"; reasons.append("opening retention and sample available")
    elif impressions >= policy["package_min_impressions"] and observed.get("ctr") is not None:
        level = "SUFFICIENT_FOR_PACKAGE"; reasons.append("impressions and Studio CTR available")
    elif views >= policy["early_min_views"]:
        level = "EARLY_DIRECTIONAL"; reasons.append("minimum directional view sample available")
    else:
        reasons.append("available evidence is below configured directional requirements")
    result = {
        "schema_name": "data_sufficiency_result", "schema_version": "1.0.0",
        "sufficiency_id": stable_id("sufficiency", normalized["snapshot_id"], level),
        "snapshot_id": normalized["snapshot_id"], "classification": level,
        "reasons": reasons, "missing_evidence": missing, "rules_applied": deepcopy(policy),
    }
    return validate("data_sufficiency_result", result)
