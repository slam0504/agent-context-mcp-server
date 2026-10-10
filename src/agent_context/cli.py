"""agent-context command-line entry point.

Limitation (Cm3): _default_config_dir() locates the shipped config/ directory relative to
this source file's own path, which only resolves correctly for an editable (`pip install
-e`) or source-tree install. A regular (non-editable) install puts this module somewhere
under site-packages with no config/ directory alongside it, so the default silently points
at a nonexistent path; such installs must always pass --config-dir explicitly.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import math
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_context.store.sync import RunResult


def _default_config_dir() -> Path:
    # See the module docstring (Cm3): only correct for an editable/source-tree install.
    return Path(__file__).resolve().parent.parent.parent / "config"


def _default_local_config_path() -> Path:
    return Path.home() / ".config" / "agent-context" / "sources.local.yaml"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent-context")
    subparsers = parser.add_subparsers(dest="command")

    inventory_parser = subparsers.add_parser("inventory", help="Read-only metadata inventory (spec 2.8)")
    inventory_parser.add_argument(
        "--config-dir", type=Path, default=_default_config_dir(),
        help="Directory containing source-policies.yaml and metadata-overrides.yaml. "
        "The default only resolves correctly for an editable/source-tree install "
        "(see this module's docstring); pass this explicitly for any other install.",
    )
    inventory_parser.add_argument("--local-config", type=Path, default=_default_local_config_path())
    inventory_parser.add_argument("--format", choices=["json", "markdown"], default="json")
    inventory_parser.add_argument("--output", type=Path, default=None)

    rebuild_parser = subparsers.add_parser("rebuild", help="Full index rebuild (spec 5.5)")
    _add_sync_common_arguments(rebuild_parser)

    reconcile_parser = subparsers.add_parser("reconcile", help="Enumerate sources and apply differences (spec 6.5)")
    _add_sync_common_arguments(reconcile_parser)
    reconcile_parser.add_argument("--source", action="append", default=None, metavar="ID", help="Limit to this source_root_id; repeatable")

    index_parser = subparsers.add_parser("index", help="Incrementally update specific paths (spec 6.2)")
    _add_sync_common_arguments(index_parser)
    index_parser.add_argument("--paths", nargs="+", type=Path, required=True, metavar="P")
    index_parser.add_argument(
        "--cwd", type=Path, default=None,
        help="Directory relative --paths are resolved against; defaults to this process's cwd "
        "(manual use only -- hooks pass their payload cwd).",
    )

    return parser


def _build_worker_parser() -> argparse.ArgumentParser:
    """The detached worker is started by launchers, never typed, so it is parsed on its own
    and stays out of `agent-context --help`."""
    parser = argparse.ArgumentParser(prog="agent-context worker")
    parser.add_argument("--token-id", required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--config-dir", type=Path, default=_default_config_dir())
    parser.add_argument("--local-config", type=Path, default=_default_local_config_path())
    return parser


def _wait_seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    # float() accepts "nan" and "inf", which would make a contended lock wait forever.
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError(f"must be a finite number >= 0, got {text!r}")
    return value


def _add_sync_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config-dir", type=Path, default=_default_config_dir())
    parser.add_argument("--local-config", type=Path, default=_default_local_config_path())
    parser.add_argument("--wait", type=_wait_seconds, default=0.0, metavar="N", help="Wait up to N seconds for the writer lock (default: do not wait)")


def _run_inventory_command(args: argparse.Namespace) -> int:
    from agent_context.config.loader import load_config
    from agent_context.inventory import report_to_json, report_to_markdown, run_inventory

    config = load_config(args.config_dir, args.local_config)
    report = run_inventory(config)
    text = report_to_json(report) if args.format == "json" else report_to_markdown(report)

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text)

    has_enumeration_error = any(s.enumeration_error is not None for s in report.sources)
    return 1 if has_enumeration_error or report.slug_index_errors else 0


def _sync_exit_code(result: "RunResult") -> int:
    if result.reason_code == "identity_collision":
        return 3
    if result.reason_code == "config_error":
        return 2
    if result.outcome in ("partial", "failed"):
        return 1
    return 0


def _run_sync_command(args: argparse.Namespace) -> int:
    from agent_context.config.loader import load_config
    from agent_context.store import sync

    config = load_config(args.config_dir, args.local_config)
    if args.command == "rebuild":
        result = sync.rebuild(config, wait_seconds=args.wait)
    elif args.command == "reconcile":
        result = sync.reconcile(config, sources=args.source, wait_seconds=args.wait)
    else:
        cwd = args.cwd if args.cwd is not None else Path.cwd()
        result = sync.index_paths(config, args.paths, cwd=cwd, wait_seconds=args.wait)

    print(json.dumps(dataclasses.asdict(result), sort_keys=True))
    return _sync_exit_code(result)


def main(argv: Sequence[str] | None = None) -> int:
    from agent_context.config.loader import ConfigError
    from agent_context.pipeline import DuplicateSourceRootIdError
    from agent_context.ownership.identity import RepoIdentityCollisionError

    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["worker"]:
        from agent_context.runtime.worker import worker_main

        worker_args = _build_worker_parser().parse_args(arguments[1:])
        return worker_main(worker_args.config_dir, worker_args.local_config, worker_args.token_id, worker_args.state_dir)

    parser = build_parser()
    args = parser.parse_args(arguments)

    if args.command in ("inventory", "rebuild", "reconcile", "index"):
        try:
            if args.command == "inventory":
                return _run_inventory_command(args)
            return _run_sync_command(args)
        except ConfigError as exc:
            # M1: every config problem (missing file, bad YAML, unknown key, ...) is a
            # located ConfigError by the time it reaches here — one line on stderr and
            # exit 2, never a traceback. Exit 2 is deliberately distinct from exit 1
            # (enumeration/slug-index errors from a successfully loaded config) so a
            # calling script can tell "bad config" apart from "config loaded, something
            # else failed".
            print(f"agent-context: {exc}", file=sys.stderr)
            return 2
        except (DuplicateSourceRootIdError, RepoIdentityCollisionError) as exc:
            # An identity invariant violation (duplicate source_root_id, or two locations
            # hashing to one repo identity), raised before any report is written -- exit 3,
            # distinct from 1 (report written, some source failed) and 2 (bad config), so no
            # caller can mistake it for a usable inventory.
            print(f"agent-context: {exc}", file=sys.stderr)
            return 3

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
