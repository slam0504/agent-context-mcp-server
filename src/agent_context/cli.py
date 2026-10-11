"""agent-context command-line entry point.

Limitation (Cm3): _default_config_dir() locates the shipped config/ directory relative to
this source file's own path, which only resolves correctly for an editable (`pip install
-e`) or source-tree install. A regular (non-editable) install puts this module somewhere
under site-packages with no config/ directory alongside it, so the default silently points
at a nonexistent path; such installs must always pass --config-dir explicitly.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_context.runtime.coordinator import CoordinatorResult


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
    _add_ignore_backoff_argument(rebuild_parser)

    reconcile_parser = subparsers.add_parser("reconcile", help="Enumerate sources and apply differences (spec 6.5)")
    _add_sync_common_arguments(reconcile_parser)
    _add_ignore_backoff_argument(reconcile_parser)
    reconcile_parser.add_argument("--source", action="append", default=None, metavar="ID", help="Limit to this source_root_id; repeatable")

    index_parser = subparsers.add_parser("index", help="Incrementally update specific paths (spec 6.2)")
    _add_sync_common_arguments(index_parser)
    index_parser.add_argument("--paths", nargs="+", type=Path, required=True, metavar="P")
    index_parser.add_argument(
        "--cwd", type=Path, default=None,
        help="Directory relative --paths are resolved against; defaults to this process's cwd "
        "(manual use only -- hooks pass their payload cwd).",
    )

    doctor_parser = subparsers.add_parser("doctor", help="Read-only health check (spec 6.1)")
    doctor_parser.add_argument("--config-dir", type=Path, default=_default_config_dir())
    doctor_parser.add_argument("--local-config", type=Path, default=_default_local_config_path())
    doctor_parser.add_argument("--json", action="store_true", help="Print the report as JSON instead of text")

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


def _add_ignore_backoff_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--ignore-backoff", action="store_true",
        help="Run even if the full-sync track (and the marker stage of the same run) is inside its retry backoff (spec 6.8)",
    )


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


def _run_doctor_command(args: argparse.Namespace) -> int:
    from agent_context.config.loader import load_config
    from agent_context.runtime import doctor
    from agent_context.runtime.statefiles import SYSTEM_CLOCK

    config = load_config(args.config_dir, args.local_config)
    report = doctor.collect(config, clock=SYSTEM_CLOCK)
    print(doctor.render_json(report) if args.json else doctor.render_text(report))
    return doctor.exit_code(report)


def _exit_code(outcome: str, reason_code: str | None) -> int:
    if reason_code == "identity_collision":
        return 3
    if reason_code == "config_error":
        return 2
    if outcome in ("partial", "failed"):
        return 1
    return 0


def _payload(result: "CoordinatorResult") -> dict[str, object]:
    """One JSON object per run. The RunResult fields keep their Plan 2a meaning (sums over the
    stages that ran); the last four are the runtime's and are always present."""
    stages = [stage for stage in (result.full_sync, result.incremental) if stage is not None]
    generations = [stage.index_generation for stage in (result.incremental, result.full_sync) if stage is not None and stage.index_generation is not None]
    return {
        "outcome": result.outcome,
        "reason_code": result.reason_code,
        "documents_written": sum(stage.documents_written for stage in stages),
        "documents_deleted": sum(stage.documents_deleted for stage in stages),
        "ingest_errors": sum(stage.ingest_errors for stage in stages),
        "failed_sources": sorted({source for stage in stages for source in stage.failed_sources}),
        "clean": result.full_sync.clean if result.full_sync is not None else False,
        "index_generation": generations[0] if generations else None,
        "message": result.message,
        "processed": [list(identity) for identity in result.incremental.processed] if result.incremental is not None else [],
        "skipped_sources": sorted({source for stage in stages for source in stage.skipped_sources}),
        "next_retry_after": result.next_retry_after.isoformat() if result.next_retry_after is not None else None,
        "launch": result.launch,
        "status_write_failed": result.status_write_failed,
        "disposition_failed": result.disposition_failed,
    }


def _run_sync_command(args: argparse.Namespace) -> int:
    from agent_context.config.loader import load_config
    from agent_context.runtime import coordinator
    from agent_context.runtime.launch import record_paths
    from agent_context.runtime.statefiles import SYSTEM_CLOCK, StateLayout
    from agent_context.runtime.worker import spawn_detached

    config = load_config(args.config_dir, args.local_config)
    layout = StateLayout.for_config(config)
    spawner = spawn_detached(("--config-dir", str(args.config_dir), "--local-config", str(args.local_config)), layout)

    if args.command == "rebuild":
        request = coordinator.RunRequest("manual_rebuild", ignore_backoff=args.ignore_backoff, wait_seconds=args.wait)
    elif args.command == "reconcile":
        sources = tuple(args.source) if args.source else None
        request = coordinator.RunRequest(
            "manual_reconcile", sources=sources, ignore_backoff=args.ignore_backoff, wait_seconds=args.wait,
        )
    else:
        request = coordinator.RunRequest("manual_index", wait_seconds=args.wait)
        cwd = args.cwd if args.cwd is not None else Path.cwd()
        try:
            layout.ensure_dirs()
            record_paths(config, layout, args.paths, cwd=cwd, reason="manual_index", tool=None, clock=SYSTEM_CLOCK)
        except OSError as exc:
            result = coordinator.CoordinatorResult("failed", "state_io_failed", None, None, None, None, None, False, str(exc))
            print(json.dumps(_payload(result), sort_keys=True))
            return _exit_code(result.outcome, result.reason_code)

    result = coordinator.run_writer(config, request, spawner=spawner)
    print(json.dumps(_payload(result), sort_keys=True))
    return _exit_code(result.outcome, result.reason_code)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    # Before the heavy imports below: a module that fails to import must not kill the worker
    # before worker_main can release its wake token.
    if arguments[:1] == ["worker"]:
        from agent_context.runtime.worker import worker_main

        worker_args = _build_worker_parser().parse_args(arguments[1:])
        return worker_main(worker_args.config_dir, worker_args.local_config, worker_args.token_id, worker_args.state_dir)

    from agent_context.config.loader import ConfigError
    from agent_context.pipeline import DuplicateSourceRootIdError
    from agent_context.ownership.identity import RepoIdentityCollisionError

    parser = build_parser()
    args = parser.parse_args(arguments)

    if args.command in ("inventory", "rebuild", "reconcile", "index", "doctor"):
        try:
            if args.command == "inventory":
                return _run_inventory_command(args)
            if args.command == "doctor":
                return _run_doctor_command(args)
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
