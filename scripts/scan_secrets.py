from __future__ import annotations

import re
import sys
from pathlib import Path


PATTERNS = {
    "google_api_key": re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    "openai_key": re.compile(r"sk-[0-9A-Za-z]{20,}"),
    "github_token": re.compile(r"gh[pousr]_[0-9A-Za-z_]{20,}"),
    "private_key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "key_query_parameter": re.compile(r"[?&]key=[^&\s]+", re.IGNORECASE),
}
SKIP = {".git", ".venv", "__pycache__", ".pytest_cache", "scan_secrets.py"}


def main() -> int:
    roots = [Path(value).resolve() for value in sys.argv[1:]] or [Path(__file__).resolve().parents[1]]
    findings: list[str] = []; scanned = 0
    for root in roots:
        paths = [root] if root.is_file() else root.rglob("*")
        for path in paths:
            if not path.is_file() or path.name in SKIP or any(part in SKIP for part in path.parts) or path.suffix.lower() in {".pyc", ".zip", ".png", ".jpg"}:
                continue
            try: text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError): continue
            scanned += 1
            findings.extend(f"{path}: {name}" for name, pattern in PATTERNS.items() if pattern.search(text))
    if findings:
        print("\n".join(findings)); return 1
    print(f"SECRET_SCAN_PASS files={scanned} findings=0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
