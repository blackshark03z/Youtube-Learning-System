from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SECRET_NAMES = {"api_key", "access_token", "refresh_token", "client_secret", "authorization", "cookie", "session_token"}


def parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    return parsed.astimezone(timezone.utc)


def utc_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def stable_id(namespace: str, *components: object) -> str:
    safe = re.sub(r"[^A-Za-z0-9_]+", "_", namespace).strip("_").lower()
    if not safe:
        raise ValueError("ID namespace is required")
    material = "\x1f".join(str(item) for item in components)
    return f"{safe}:{hashlib.sha256(material.encode('utf-8')).hexdigest()[:20]}"


def reject_secret_fields(value: Any, path: str = "$") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key).casefold() in SECRET_NAMES:
                raise ValueError(f"secret field is forbidden at {path}.{key}")
            reject_secret_fields(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            reject_secret_fields(child, f"{path}[{index}]")


def validate_portable_path(value: str) -> str:
    if re.match(r"^[A-Za-z]:[\\/]", value) or value.startswith(("/", "\\")):
        raise ValueError("path must be relative")
    if ".." in Path(value).parts:
        raise ValueError("path traversal is forbidden")
    return Path(value).as_posix()


def canonical_json(value: Any) -> str:
    reject_secret_fields(value)
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
