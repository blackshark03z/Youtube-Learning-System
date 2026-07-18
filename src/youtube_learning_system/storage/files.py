from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ..common import canonical_json


def read_json(path: Path | str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _atomic_write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return path


def write_json(path: Path | str, value: Any) -> Path:
    return _atomic_write(Path(path), canonical_json(value))


def write_text(path: Path | str, value: str) -> Path:
    return _atomic_write(Path(path), value.rstrip() + "\n")
