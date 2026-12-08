"""Offline evaluation tool. `freeze` turns a cases draft plus the current index into a dataset
directory under eval/local/ (gitignored)."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import sqlite3
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from agent_context.cli import _default_config_dir, _default_local_config_path
from agent_context.config.loader import ConfigError, load_config
from agent_context.evalkit.freeze import freeze_dataset
from agent_context.evalkit.run import run_eval
from agent_context.query.errors import QueryError
from agent_context.runtime.statefiles import SYSTEM_CLOCK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="eval")
    sub = parser.add_subparsers(dest="command", required=True)
    freeze = sub.add_parser("freeze", help="freeze a cases draft and the current index into a dataset directory")
    freeze.add_argument("--cases", type=Path, required=True, help="path to the cases draft")
    freeze.add_argument("--out", type=Path, required=True, help="new dataset directory, e.g. eval/local/<name>")
    freeze.add_argument("--config-dir", type=Path, default=_default_config_dir())
    freeze.add_argument("--local-config", type=Path, default=_default_local_config_path())
    run = sub.add_parser("run", help="score cases of one partition in manual, auto, or both modes")
    run.add_argument("--dataset", type=Path, required=True, help="frozen dataset directory")
    run.add_argument("--partition", choices=("calibration", "holdout"), required=True)
    run.add_argument("--workdir", type=Path, default=None, help="scratch directory (default: a temporary one)")
    run.add_argument("--modes", choices=("manual", "auto", "all"), default="manual", help="evaluation modes (default: manual)")
    run.add_argument("--baseline", type=Path, default=None, help="prior manual report JSON path for recall drop gate")
    run.add_argument("--gates", action="store_true", help="enforce spec 8.6 gates (exit 2 if any gate fails)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "run":
        return _run_command(args)
    try:
        config = load_config(args.config_dir, args.local_config)
        manifest = freeze_dataset(
            config, args.config_dir, args.local_config, args.cases, args.out, clock=SYSTEM_CLOCK
        )
    except (ValueError, OSError, RuntimeError, ConfigError, QueryError, sqlite3.Error) as exc:
        print(f"eval: {exc}", file=sys.stderr)
        return 1
    print(f"froze {manifest.case_count} cases, {manifest.documents} documents -> {args.out}")
    return 0


def _print_notes(exc: BaseException) -> None:
    for note in getattr(exc, "__notes__", ()):
        print(f"eval: {note}", file=sys.stderr)


def _selected_modes(flag: str) -> tuple[str, ...]:
    if flag == "all":
        return ("manual", "auto")
    return (flag,)


def _run_command(args: argparse.Namespace) -> int:
    selected = _selected_modes(args.modes)
    try:
        ctx = tempfile.TemporaryDirectory() if args.workdir is None else nullcontext(args.workdir)
        with ctx as scratch:
            workdir = Path(scratch)
            if args.workdir is not None:
                workdir.mkdir(mode=0o700, parents=True, exist_ok=True)
            report = run_eval(
                args.dataset, partition=args.partition, workdir=workdir, modes=selected, baseline=args.baseline
            )
    except (ValueError, OSError, RuntimeError, ConfigError, QueryError, sqlite3.Error) as exc:
        print(f"eval: {exc}", file=sys.stderr)
        _print_notes(exc)
        return 1
    except KeyError as exc:
        print(f"eval: dataset manifest is missing key {exc}", file=sys.stderr)
        _print_notes(exc)
        return 1
    if report.auto is None:
        print(f"scored {len(report.cases)} cases -> {report.md_path}")
    elif "manual" in selected:
        print(f"scored {len(report.cases)} manual and {len(report.auto['cases'])} auto cases -> {report.md_path}")
    else:
        print(f"scored {len(report.auto['cases'])} auto cases -> {report.md_path}")
    if args.gates:
        failed = [g["name"] for g in report.gates if g["status"] == "fail"]
        if failed:
            print(f"eval: gates failed: {', '.join(failed)}", file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
