"""Offline evaluation tool. `freeze` turns a cases draft plus the current index into a dataset
directory under eval/local/ (gitignored)."""
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from agent_context.cli import _default_config_dir, _default_local_config_path
from agent_context.config.loader import load_config
from agent_context.evalkit.freeze import freeze_dataset
from agent_context.runtime.statefiles import SYSTEM_CLOCK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="eval")
    sub = parser.add_subparsers(dest="command", required=True)
    freeze = sub.add_parser("freeze", help="freeze a cases draft and the current index into a dataset directory")
    freeze.add_argument("--cases", type=Path, required=True, help="path to the cases draft")
    freeze.add_argument("--out", type=Path, required=True, help="new dataset directory, e.g. eval/local/<name>")
    freeze.add_argument("--config-dir", type=Path, default=_default_config_dir())
    freeze.add_argument("--local-config", type=Path, default=_default_local_config_path())
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config_dir, args.local_config)
        manifest = freeze_dataset(
            config, args.config_dir, args.local_config, args.cases, args.out, clock=SYSTEM_CLOCK
        )
    except (ValueError, OSError) as exc:
        print(f"eval: {exc}", file=sys.stderr)
        return 1
    print(f"froze {manifest.case_count} cases, {manifest.documents} documents -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
