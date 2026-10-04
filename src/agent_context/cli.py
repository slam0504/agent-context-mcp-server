"""agent-context command-line entry point.

Limitation (Cm3): _default_config_dir() locates the shipped config/ directory relative to
this source file's own path, which only resolves correctly for an editable (`pip install
-e`) or source-tree install. A regular (non-editable) install puts this module somewhere
under site-packages with no config/ directory alongside it, so the default silently points
at a nonexistent path; such installs must always pass --config-dir explicitly.
"""
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path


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

    return parser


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


def main(argv: Sequence[str] | None = None) -> int:
    from agent_context.config.loader import ConfigError
    from agent_context.inventory import DuplicateSourceRootIdError
    from agent_context.ownership.identity import RepoIdentityCollisionError

    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "inventory":
        try:
            return _run_inventory_command(args)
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
