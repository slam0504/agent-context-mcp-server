"""CLI entrypoint for ``agent-context workflow <role> ...`` (M5).

Uses early dispatch from ``agent_context.cli.main`` before heavy imports so read-only
workflow calls never import writer, sync, pipeline, hook, or MCP modules, and usage
errors map strictly to exit 64 (``USAGE_ERROR``) rather than argparse's default exit 2.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, NoReturn, TextIO

from agent_context.workflow_adapter.adapter import (
    mask_paths,
    run_auditor,
    run_builder,
    run_explorer,
    run_planner,
)
from agent_context.workflow_adapter.contract import (
    EXIT_USAGE_ERROR,
    READONLY_ROLES,
    ROLES,
)

_USAGE_SUMMARY = (
    "usage: agent-context workflow <explorer|planner|builder|auditor> "
    "[--text TEXT | --doc SRC_ID/REL_PATH | --report FILE] "
    "[--project P | --cwd D] [--scope default|all] [--limit N] "
    "[--config-dir D] [--local-config F]"
)


class _WorkflowUsageError(Exception):
    """Raised by the custom ArgumentParser instead of calling sys.exit(2)."""


class _WorkflowArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs["add_help"] = False
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> NoReturn:
        raise _WorkflowUsageError(message)

    def exit(self, status: int = 0, message: str | None = None) -> NoReturn:
        raise _WorkflowUsageError((message or _USAGE_SUMMARY).strip())


def _emit(
    exit_code: int,
    body: dict[str, Any],
    stderr_line: str | None,
    *,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    stdout.write(json.dumps(body, sort_keys=True, ensure_ascii=False) + "\n")
    stdout.flush()
    if stderr_line is not None:
        stderr.write(stderr_line + "\n")
        stderr.flush()
    return exit_code


def _usage_error(role: str, message: str, *, stdout: TextIO, stderr: TextIO) -> int:
    masked = mask_paths(message)
    body = {
        "role": role,
        "ok": False,
        "payload": {"error": {"code": "USAGE_ERROR", "message": masked}},
    }
    return _emit(EXIT_USAGE_ERROR, body, f"USAGE_ERROR: {masked}", stdout=stdout, stderr=stderr)


def _non_empty_str(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("value must not be empty")
    return value


def _limit_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid int value: {value!r}") from exc
    if not 1 <= parsed <= 20:
        raise argparse.ArgumentTypeError("limit must be between 1 and 20")
    return parsed


def _add_common_args(parser: argparse.ArgumentParser) -> None:
    target_group = parser.add_mutually_exclusive_group()
    target_group.add_argument("--project", type=_non_empty_str, default=None)
    target_group.add_argument("--cwd", type=_non_empty_str, default=None)
    parser.add_argument("--scope", choices=("default", "all"), default="default")
    parser.add_argument("--config-dir", type=Path, default=None)
    parser.add_argument("--local-config", type=Path, default=None)


def _build_role_parser(role: str) -> _WorkflowArgumentParser:
    parser = _WorkflowArgumentParser(prog=f"agent-context workflow {role}")
    _add_common_args(parser)
    if role in ("explorer", "planner"):
        parser.add_argument("--text", type=_non_empty_str, required=True)
        parser.add_argument("--limit", type=_limit_int, default=10)
    elif role == "builder":
        parser.add_argument("--doc", action="append", required=True)
    elif role == "auditor":
        parser.add_argument("--report", type=_non_empty_str, required=True)
    return parser


def run(
    argv: Sequence[str],
    stdout: TextIO = sys.stdout,
    stderr: TextIO = sys.stderr,
) -> int:
    """Execute ``agent-context workflow <role> ...`` and return the contract exit code."""
    args_list = list(argv)
    if not args_list:
        return _usage_error("workflow", _USAGE_SUMMARY, stdout=stdout, stderr=stderr)

    role = args_list[0]
    rest = args_list[1:]

    if role in ("-h", "--help"):
        return _usage_error("workflow", _USAGE_SUMMARY, stdout=stdout, stderr=stderr)

    if role == "sentinel":
        return _usage_error(
            "sentinel",
            "sentinel role is not supported in read-only agent-context workflow adapter",
            stdout=stdout,
            stderr=stderr,
        )

    if role not in READONLY_ROLES:
        allowed = ", ".join(ROLES)
        return _usage_error(
            "workflow",
            f"unknown workflow role {role!r}; expected one of: {allowed}",
            stdout=stdout,
            stderr=stderr,
        )

    parser = _build_role_parser(role)
    try:
        parsed = parser.parse_args(rest)
    except _WorkflowUsageError as exc:
        return _usage_error(role, str(exc), stdout=stdout, stderr=stderr)

    if role == "explorer":
        code, body, err = run_explorer(
            parsed.text,
            project=parsed.project,
            cwd=parsed.cwd,
            scope=parsed.scope,
            limit=parsed.limit,
            config_dir=parsed.config_dir,
            local_config=parsed.local_config,
        )
    elif role == "planner":
        code, body, err = run_planner(
            parsed.text,
            project=parsed.project,
            cwd=parsed.cwd,
            scope=parsed.scope,
            limit=parsed.limit,
            config_dir=parsed.config_dir,
            local_config=parsed.local_config,
        )
    elif role == "builder":
        code, body, err = run_builder(
            parsed.doc,
            project=parsed.project,
            cwd=parsed.cwd,
            scope=parsed.scope,
            config_dir=parsed.config_dir,
            local_config=parsed.local_config,
        )
    else:
        code, body, err = run_auditor(
            parsed.report,
            project=parsed.project,
            cwd=parsed.cwd,
            scope=parsed.scope,
            config_dir=parsed.config_dir,
            local_config=parsed.local_config,
        )

    return _emit(code, body, err, stdout=stdout, stderr=stderr)
