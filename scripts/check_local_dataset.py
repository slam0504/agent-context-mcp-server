"""CLI to verify permissions, case coverage, SHA-256 integrity, sidecars, and git isolation of a frozen local dataset."""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from agent_context.evalkit.localcheck import LocalCheckReport, check_local_dataset


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="check_local_dataset")
    parser.add_argument("dataset", type=Path, help="frozen local dataset directory, e.g. eval/local/<dataset>")
    parser.add_argument("--min-positive", type=int, default=20, help="minimum positive cases (default: 20)")
    parser.add_argument("--min-auto-negative", type=int, default=10, help="minimum auto negative cases (default: 10)")
    parser.add_argument(
        "--min-rank-constraints", type=int, default=1, help="minimum total rank_constraints (default: 1)"
    )
    parser.add_argument("--repo-root", type=Path, default=None, help="git repository root for isolation checks")
    parser.add_argument("--json", action="store_true", dest="json_output", help="emit JSON report to stdout")
    return parser


def _format_text(report: LocalCheckReport) -> str:
    status = "PASS" if report.passed else "FAIL"
    lines = [f"{status}: {report.dataset}"]
    for item in report.checks:
        tag = "PASS" if item.passed else "FAIL"
        lines.append(f"  [{tag}] {item.name}: {item.detail}")
    if report.errors:
        lines.append("Failures:")
        for err in report.errors:
            lines.append(f"  - {err}")
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = check_local_dataset(
            args.dataset,
            min_positive=args.min_positive,
            min_auto_negative=args.min_auto_negative,
            min_rank_constraints=args.min_rank_constraints,
            repo_root=args.repo_root,
        )
    except (ValueError, OSError) as exc:
        print(f"check_local_dataset: {exc}", file=sys.stderr)
        return 1

    if args.json_output:
        sys.stdout.write(json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(_format_text(report))
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
