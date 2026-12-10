"""CLI for analyzing UserPromptSubmit shadow logs (Plan 5 M3 / C4)."""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from agent_context.evalkit.shadow import (
    analyze_shadow_dir,
    export_negative_candidates,
    render_shadow_markdown,
    write_private_text,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="shadow_report")
    parser.add_argument("--shadow-dir", type=Path, required=True, help="path to state/shadow directory")
    parser.add_argument("--format", choices=("json", "md"), required=True, help="report output format")
    parser.add_argument("--out", type=Path, default=None, help="optional path to write report")
    parser.add_argument(
        "--export-negatives",
        type=Path,
        default=None,
        help="optional path to export negative-review candidates (0600)",
    )
    parser.add_argument(
        "--fail-on-loss",
        action="store_true",
        help="exit with code 2 when any D14 detectable loss is found",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = analyze_shadow_dir(args.shadow_dir)
        if args.format == "json":
            output = json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n"
        else:
            output = render_shadow_markdown(report)

        if args.out is not None:
            write_private_text(args.out, output)
        else:
            sys.stdout.write(output)

        if args.export_negatives is not None:
            export_negative_candidates(args.shadow_dir, args.export_negatives)
    except (OSError, ValueError) as exc:
        print(f"shadow_report: {exc}", file=sys.stderr)
        return 1

    if args.fail_on_loss and report.loss_detected:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
