from __future__ import annotations

from pathlib import Path
from typing import Any

from ..storage import read_json


REQUIRED = ("portfolio_id", "channel_id", "content_project_id", "topic_candidate_id", "package_id", "package_version", "workflow_version", "domain_profile")


def import_research_identity(path: Path | str, publishing_package_path: Path | str | None = None) -> dict[str, Any]:
    identity_path = Path(path)
    source = read_json(identity_path)
    package = source.get("publishing_package", source.get("publishing_package_file", {}))
    identity = {key: source.get(key, package.get(key)) for key in REQUIRED}
    missing = [key for key, value in identity.items() if value in (None, "")]
    if missing:
        raise ValueError("research identity is missing: " + ", ".join(missing))
    identity.update({
        "production_handoff_source": identity_path.name,
        "title_used": source.get("title_used", package.get("primary_title", "")),
        "thumbnail_package_version": source.get("thumbnail_package_version", identity["package_version"]),
        "topic_premise": source.get("topic_premise", ""),
        "research_context": source.get("research_context", {}),
    })
    package_reference = publishing_package_path or source.get("publishing_package_path")
    if package_reference:
        package_path = Path(package_reference)
        if publishing_package_path and not package_path.is_absolute():
            package_path = package_path.resolve()
        elif not package_path.is_absolute():
            package_path = identity_path.parent / package_path
        package_text = package_path.read_text(encoding="utf-8-sig")
        identity["publishing_package_source"] = package_path.name
        identity["publishing_package_markdown"] = package_text
    else:
        identity["publishing_package_source"] = None
        identity["publishing_package_markdown"] = ""
    return identity


def validate_identity_match(identity: dict[str, Any], snapshot: dict[str, Any]) -> None:
    if identity["channel_id"] != snapshot["channel_id"]:
        raise ValueError("mixed project/channel input: analytics channel does not match Research identity")
    expected = identity.get("youtube_video_id")
    if expected and expected != snapshot["video_id"]:
        raise ValueError("mixed project/video input: analytics video does not match Research identity")
