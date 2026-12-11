"""Safely merge agent-context Claude Code hooks into settings.json (Stage D M4 / D3)."""
from __future__ import annotations

import argparse
import json
import os
import shlex
import stat
import sys
import tempfile
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

POST_TOOL_USE_MATCHER = "Write|Edit|NotebookEdit"
_FILE_MODE = 0o600


class ApplyHooksError(Exception):
    """Raised when settings.json cannot be parsed, validated, or written safely."""


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for apply_claude_hooks."""
    parser = argparse.ArgumentParser(
        prog="apply_claude_hooks",
        description="Idempotently merge PostToolUse and SessionStart agent-context hooks into Claude Code settings.json.",
    )
    parser.add_argument("--settings", type=Path, required=True, help="Path to Claude Code settings.json")
    parser.add_argument("--ac-python", type=Path, default=None, help="Path to the agent-context Python executable")
    parser.add_argument("--ac-root", type=Path, default=None, help="Path to the agent-context repository root")
    parser.add_argument("--config-dir", type=Path, required=True, help="Path to agent-context config directory")
    parser.add_argument("--local-config", type=Path, required=True, help="Path to sources.local.yaml")
    parser.add_argument(
        "--command-prefix",
        type=str,
        default=None,
        help="Optional command prefix overriding 'PYTHONPATH=<ac_root>/src <ac_python> -B -m agent_context.cli'",
    )
    parser.add_argument("--dry-run", action="store_true", help="Preview merged JSON without writing files or backups")
    parser.add_argument("--backup", action="store_true", help="Write settings.json.bak-<timestamp> before modifying")
    return parser


def build_command_prefix(
    *,
    ac_python: Path | None,
    ac_root: Path | None,
    command_prefix: str | None,
) -> str:
    """Build the command prefix used to invoke agent_context.cli."""
    if command_prefix is not None:
        stripped = command_prefix.strip()
        if not stripped:
            raise ApplyHooksError("--command-prefix must not be empty")
        return stripped
    if ac_python is None or ac_root is None:
        raise ApplyHooksError("--ac-python and --ac-root are required unless --command-prefix is provided")
    src_dir = ac_root / "src"
    return f"PYTHONPATH={shlex.quote(str(src_dir))} {shlex.quote(str(ac_python))} -B -m agent_context.cli"


def build_hook_command(prefix: str, event: str, *, config_dir: Path, local_config: Path) -> str:
    """Build a single Claude Code hook command line for the given hook event."""
    return (
        f"{prefix} hook {event} "
        f"--config-dir {shlex.quote(str(config_dir))} "
        f"--local-config {shlex.quote(str(local_config))}"
    )


def _load_settings(settings_path: Path) -> tuple[dict[str, Any], bytes | None]:
    if not settings_path.exists():
        return {}, None
    if settings_path.is_dir():
        raise ApplyHooksError(f"{settings_path}: target is a directory")
    try:
        raw_bytes = settings_path.read_bytes()
    except OSError as exc:
        raise ApplyHooksError(f"{settings_path}: failed to read: {exc}") from exc
    try:
        decoded = raw_bytes.decode("utf-8")
        parsed = json.loads(decoded)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ApplyHooksError(f"{settings_path}: invalid UTF-8 JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ApplyHooksError(f"{settings_path}: top-level JSON value must be an object")
    return parsed, raw_bytes


def _has_hook_command(entries: list[Any], *, matcher: str | None, command: str) -> bool:
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if matcher is None:
            if "matcher" in entry and entry["matcher"] is not None:
                continue
        elif entry.get("matcher") != matcher:
            continue
        inner = entry.get("hooks")
        if not isinstance(inner, list):
            continue
        for item in inner:
            if isinstance(item, dict) and item.get("type") == "command" and item.get("command") == command:
                return True
    return False


def merge_claude_hooks(
    settings: dict[str, Any],
    *,
    post_tool_use_command: str,
    session_start_command: str,
) -> tuple[dict[str, Any], bool]:
    """Return a merged copy of settings and whether any hook entry was added."""
    merged: dict[str, Any] = dict(settings)
    if "hooks" not in merged:
        hooks: dict[str, Any] = {}
    elif isinstance(merged["hooks"], dict):
        hooks = dict(merged["hooks"])
    else:
        raise ApplyHooksError("settings.hooks must be a JSON object when present")

    changed = False
    specs = (
        ("PostToolUse", POST_TOOL_USE_MATCHER, post_tool_use_command),
        ("SessionStart", None, session_start_command),
    )
    for event_key, matcher, command in specs:
        if event_key not in hooks:
            entries: list[Any] = []
        elif isinstance(hooks[event_key], list):
            entries = list(hooks[event_key])
        else:
            raise ApplyHooksError(f"settings.hooks.{event_key} must be a JSON array when present")

        if not _has_hook_command(entries, matcher=matcher, command=command):
            new_entry: dict[str, Any] = {}
            if matcher is not None:
                new_entry["matcher"] = matcher
            new_entry["hooks"] = [{"type": "command", "command": command}]
            entries.append(new_entry)
            changed = True
        hooks[event_key] = entries

    merged["hooks"] = hooks
    return merged, changed


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    """Atomically write bytes to target via a same-directory temp file with 0600 permissions."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        os.chmod(fd, _FILE_MODE)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, _FILE_MODE)
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _next_backup_path(settings_path: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate = settings_path.parent / f"{settings_path.name}.bak-{stamp}"
    counter = 1
    while candidate.exists():
        candidate = settings_path.parent / f"{settings_path.name}.bak-{stamp}-{counter}"
        counter += 1
    return candidate


def apply_claude_hooks(
    *,
    settings_path: Path,
    ac_python: Path | None,
    ac_root: Path | None,
    config_dir: Path,
    local_config: Path,
    command_prefix: str | None = None,
    dry_run: bool = False,
    backup: bool = False,
) -> tuple[dict[str, Any], bool, Path | None]:
    """Load, validate, merge, and optionally write Claude Code settings.json."""
    prefix = build_command_prefix(ac_python=ac_python, ac_root=ac_root, command_prefix=command_prefix)
    post_cmd = build_hook_command(prefix, "post-tool-use", config_dir=config_dir, local_config=local_config)
    session_cmd = build_hook_command(prefix, "session-start", config_dir=config_dir, local_config=local_config)

    current, original_bytes = _load_settings(settings_path)
    merged, changed = merge_claude_hooks(
        current,
        post_tool_use_command=post_cmd,
        session_start_command=session_cmd,
    )

    if dry_run:
        return merged, changed, None

    backup_path: Path | None = None
    if changed:
        if backup and original_bytes is not None:
            backup_path = _next_backup_path(settings_path)
            _atomic_write_bytes(backup_path, original_bytes)
        payload = (json.dumps(merged, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        _atomic_write_bytes(settings_path, payload)
    elif settings_path.exists() and stat.S_IMODE(settings_path.stat().st_mode) != _FILE_MODE:
        os.chmod(settings_path, _FILE_MODE)

    return merged, changed, backup_path


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for apply_claude_hooks."""
    args = build_parser().parse_args(argv)
    try:
        merged, changed, backup_path = apply_claude_hooks(
            settings_path=args.settings,
            ac_python=args.ac_python,
            ac_root=args.ac_root,
            config_dir=args.config_dir,
            local_config=args.local_config,
            command_prefix=args.command_prefix,
            dry_run=args.dry_run,
            backup=args.backup,
        )
    except (ApplyHooksError, OSError) as exc:
        print(f"apply_claude_hooks: {exc}", file=sys.stderr)
        return 1

    if args.dry_run:
        sys.stdout.write(json.dumps(merged, indent=2, ensure_ascii=False) + "\n")
    else:
        status = "updated" if changed else "unchanged"
        msg = f"apply_claude_hooks: {status} {args.settings}"
        if backup_path is not None:
            msg += f" (backup: {backup_path})"
        print(msg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
