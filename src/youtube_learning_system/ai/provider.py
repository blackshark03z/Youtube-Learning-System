from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Protocol

from ..schemas import validate


@dataclass(frozen=True)
class AIConfig:
    enabled: bool = False
    provider: str = "disabled"
    model: str = ""
    reasoning: str = "standard"


def load_ai_config(env: dict[str, str] | None = None) -> AIConfig:
    values = env or os.environ
    return AIConfig(
        enabled=values.get("LEARNING_AI_ENABLED", "false").casefold() in {"1", "true", "yes"},
        provider=values.get("LEARNING_AI_PROVIDER", "disabled"),
        model=values.get("LEARNING_AI_MODEL", ""),
        reasoning=values.get("LEARNING_AI_REASONING", "standard"),
    )


class AIProvider(Protocol):
    def propose(self, context: dict[str, Any]) -> dict[str, Any]: ...


class DisabledProvider:
    def propose(self, context: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("AI integration is disabled")


class MockProvider:
    def __init__(self, response: dict[str, Any]):
        self.response = response

    def propose(self, context: dict[str, Any]) -> dict[str, Any]:
        return validate_ai_proposal(self.response)


def validate_ai_proposal(value: dict[str, Any]) -> dict[str, Any]:
    proposal = validate("diagnosis_proposal", dict(value["diagnosis"]))
    if proposal["operator_status"] != "PROPOSED":
        raise ValueError("AI diagnosis cannot set an operator-approved status")
    learnings = [validate("learning_proposal", dict(item)) for item in value.get("learning_proposals", [])]
    if any(item["status"] != "PROPOSED" for item in learnings):
        raise ValueError("AI cannot approve or reject learning proposals")
    return {"diagnosis": proposal, "learning_proposals": learnings, "next_experiment": str(value.get("next_experiment", "")), "next_research_brief_proposal": dict(value.get("next_research_brief_proposal", {}))}
