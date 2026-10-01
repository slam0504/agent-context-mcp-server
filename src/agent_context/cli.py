"""agent-context command-line entry point."""
from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path


def _default_config_dir() -> Path:
    return Path(__file__).resolve().parent.parent.parent / "config"


def _default_local_config_path() -> Path:
    return Path.home() / ".config" / "agent-context" / "sources.local.yaml"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent-context")
    subparsers = parser.add_subparsers(dest="command")

    inventory_parser = subparsers.add_parser("inventory", help="Read-only metadata inventory (spec 2.8)")
    inventory_parser.add_argument("--config-dir", type=Path, default=_default_config_dir())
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
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "inventory":
        return _run_inventory_command(args)

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
