from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from .analytics import import_snapshot
from .experiments import approve_in_review, create_review, export_brief, reject_in_review, validate_review
from .schemas import SchemaRegistry
from .storage import write_json
from .version import __version__


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="youtube_learning_system", description="File-based YouTube Learning System MVP")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="Show MVP readiness and boundaries")

    imports = commands.add_parser("import", help="Import source data").add_subparsers(dest="import_command", required=True)
    analytics = imports.add_parser("analytics", help="Import and validate an analytics snapshot")
    analytics.add_argument("--input", required=True); analytics.add_argument("--output", required=True)

    reviews = commands.add_parser("review", help="Create or validate a performance review").add_subparsers(dest="review_command", required=True)
    create = reviews.add_parser("create", help="Create a review with no automatic approvals")
    create.add_argument("--identity", required=True); create.add_argument("--publishing-package"); create.add_argument("--analytics", required=True); create.add_argument("--output-dir", required=True); create.add_argument("--mock-ai")
    validate_parser = reviews.add_parser("validate", help="Validate all five review outputs")
    validate_parser.add_argument("--review-dir", required=True)

    learnings = commands.add_parser("learning", help="Apply an operator decision").add_subparsers(dest="learning_command", required=True)
    approve = learnings.add_parser("approve", help="Approve one proposed learning")
    approve.add_argument("--review-dir", required=True); approve.add_argument("--learning-id", required=True); approve.add_argument("--reason", required=True)
    approve.add_argument("--approved-at", default=None); approve.add_argument("--portfolio-promotion", action="store_true"); approve.add_argument("--strong-rationale")
    reject = learnings.add_parser("reject", help="Reject one proposed learning")
    reject.add_argument("--review-dir", required=True); reject.add_argument("--learning-id", required=True); reject.add_argument("--reason", required=True); reject.add_argument("--decided-at", default=None)

    briefs = commands.add_parser("brief", help="Export the next Research Brief").add_subparsers(dest="brief_command", required=True)
    brief = briefs.add_parser("export", help="Regenerate next_research_brief.md from approved stores")
    brief.add_argument("--review-dir", required=True)
    return parser


def execute(args: argparse.Namespace) -> int:
    if args.command == "status":
        registry = SchemaRegistry()
        print(json.dumps({
            "version": __version__, "schema_version": "1.0.0", "schema_count": len(registry.records),
            "analytics_import": "READY", "metric_engine": "DETERMINISTIC", "ai_default": "DISABLED",
            "operator_approval": "REQUIRED", "oauth": "OUT_OF_SCOPE", "database": "OUT_OF_SCOPE",
            "research_system": "EXTERNAL_READ_ONLY", "youtube_auto": "EXTERNAL_UNCHANGED",
        }, indent=2, sort_keys=True))
    elif args.command == "import":
        snapshot = import_snapshot(args.input); write_json(args.output, snapshot); print(args.output)
    elif args.command == "review" and args.review_command == "create":
        paths = create_review(args.identity, args.analytics, args.output_dir, publishing_package_path=args.publishing_package, mock_ai_path=args.mock_ai)
        print(json.dumps({"status": "CREATED_PENDING_OPERATOR", "outputs": [str(path) for path in paths]}, indent=2))
    elif args.command == "review":
        print(json.dumps(validate_review(args.review_dir), indent=2, sort_keys=True))
    elif args.command == "learning" and args.learning_command == "approve":
        approve_in_review(args.review_dir, args.learning_id, args.reason, args.approved_at or _now(), portfolio_promotion=args.portfolio_promotion, strong_rationale=args.strong_rationale)
        print("LEARNING_APPROVED_BY_OPERATOR")
    elif args.command == "learning":
        reject_in_review(args.review_dir, args.learning_id, args.reason, args.decided_at or _now()); print("LEARNING_REJECTED_BY_OPERATOR")
    elif args.command == "brief":
        print(export_brief(args.review_dir))
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return execute(build_parser().parse_args(argv))
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
