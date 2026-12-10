"""CLI for synthetic latency and hook deadline benchmarks (spec 8.6, contract C5).

Complements `scripts/bench_sync.py` (which measures rebuild / reconcile / index --paths).
All measurements use an isolated synthetic corpus and temporary directory, never reading the
user's real configuration or data.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from agent_context.evalkit import bench

_SUITE_MAP: dict[str, tuple[bench.SuiteKey, ...]] = {
    "hook": ("hook_no_deadline",),
    "deadline": ("hook_deadline",),
    "search": ("search_cold",),
    "reader": ("reader_under_writer",),
    "all": bench.ALL_SUITES,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bench_latency",
        description="Synthetic latency and hook deadline benchmark (complements scripts/bench_sync.py).",
    )
    parser.add_argument(
        "--suite",
        choices=("hook", "deadline", "search", "reader", "all"),
        default="all",
        help="Benchmark suite to run (default: all)",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=20,
        help="Number of iterations per selected suite (default: 20)",
    )
    parser.add_argument(
        "--format",
        choices=("json", "md"),
        default="json",
        help="Output format (default: json)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Write report to PATH instead of stdout",
    )
    parser.add_argument(
        "--enforce",
        action="store_true",
        help="Exit 2 when any evaluated gate has status 'fail' (default: report-only, exit 0)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.runs < 1:
        print(f"bench_latency: --runs must be >= 1, got {args.runs}", file=sys.stderr)
        return 1

    try:
        report = bench.run_benchmarks(suites=_SUITE_MAP[args.suite], runs=args.runs)
        report["report_only"] = not args.enforce
        text = (
            json.dumps(report, indent=2, ensure_ascii=False)
            if args.format == "json"
            else bench.render_markdown(report)
        )
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(text, encoding="utf-8")
        else:
            print(text)
    except Exception as exc:
        print(f"bench_latency: {exc}", file=sys.stderr)
        return 1

    if args.enforce and any(gate.get("status") == "fail" for gate in report.get("gates", ())):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
