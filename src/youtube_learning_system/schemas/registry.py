from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from ..common import reject_secret_fields


def _repository() -> Path:
    for candidate in Path(__file__).resolve().parents:
        if (candidate / "schemas" / "catalog.json").exists():
            return candidate
    raise FileNotFoundError("schemas/catalog.json not found")


class SchemaRegistry:
    def __init__(self, root: Path | str | None = None):
        self.root = Path(root).resolve() if root else _repository()
        catalog = json.loads((self.root / "schemas" / "catalog.json").read_text(encoding="utf-8"))
        self.records = {item["schema_name"]: item for item in catalog["schemas"]}

    def load(self, name: str) -> dict[str, Any]:
        return json.loads((self.root / self.records[name]["path"]).read_text(encoding="utf-8"))

    def validate(self, name: str, value: dict[str, Any]) -> list[str]:
        validator = Draft202012Validator(self.load(name), format_checker=FormatChecker())
        return [error.message for error in sorted(validator.iter_errors(value), key=lambda item: list(item.path))]


def validate(name: str, value: dict[str, Any], registry: SchemaRegistry | None = None) -> dict[str, Any]:
    reject_secret_fields(value)
    errors = (registry or SchemaRegistry()).validate(name, value)
    if errors:
        raise ValueError("; ".join(errors))
    return value
