#!/usr/bin/env python3
"""Generate and verify sources.local.yaml using Python 3.9+ standard library only.

Memory root defaults:
    An agent-neutral standalone installation cannot assume a user-specific
    ``ai-agent-config`` repository exists on disk, so ``approved_memory`` and
    ``review_memory`` default under ``<home>/.config/agent-context/memories/{approved,review}``
    (see ``DEFAULT_APPROVED_MEMORY_RELPATH`` and ``DEFAULT_REVIEW_MEMORY_RELPATH``).
    Existing ``ai-agent-config/memories/{approved,review}`` setups remain fully
    supported via ``--approved-memory-dir`` and ``--review-memory-dir`` overrides.
"""
from __future__ import annotations

import argparse
import os
import re
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_PREFLIGHT = 3
EXIT_CONFLICT = 4

DEFAULT_APPROVED_MEMORY_RELPATH = ".config/agent-context/memories/approved"
DEFAULT_REVIEW_MEMORY_RELPATH = ".config/agent-context/memories/review"

KNOWN_AGENT_SOURCE_KINDS: tuple[str, ...] = (
    "claude_auto_memory",
    "codex_rollout_summaries",
    "codex_raw_memories",
)

EXCLUDE_DIRS: tuple[str, ...] = (
    "node_modules",
    ".git",
    ".venv",
    "vendor",
    "dist",
    "build",
)


class PreflightError(Exception):
    """Raised when CLI inputs fail preflight validation."""


def _is_yaml_unsafe_char(ch: str) -> bool:
    """Return True if ch is a C0/C1 control, surrogate, line separator, or YAML nonchar."""
    code = ord(ch)
    return (
        code < 0x20
        or 0x7F <= code <= 0x9F
        or 0xD800 <= code <= 0xDFFF
        or code in (0x2028, 0x2029, 0xFFFE, 0xFFFF)
    )


def _validate_yaml_safe_text(value: str, label: str) -> None:
    """Reject characters that YAML 1.1 SafeLoader rewrites or rejects."""
    for ch in value:
        if _is_yaml_unsafe_char(ch):
            raise PreflightError(
                f"{label}: path must not contain control or YAML-unsafe character U+{ord(ch):04X}"
            )


def _validate_abs_non_root_path(raw: str, flag_name: str) -> str:
    """Validate and normalize an absolute non-root path without resolving symlinks."""
    if not raw or not raw.strip():
        raise PreflightError(f"{flag_name}: path must not be empty")
    if "\x00" in raw:
        raise PreflightError(f"{flag_name}: path must not contain NUL bytes")
    _validate_yaml_safe_text(raw, flag_name)
    if not raw.startswith("/"):
        raise PreflightError(f"{flag_name}: path must be absolute, got {raw!r}")

    normalized = os.path.normpath(raw)
    if normalized.startswith("//"):
        normalized = "/" + normalized.lstrip("/")
    if normalized == "/":
        raise PreflightError(f"{flag_name}: path must not be the filesystem root '/'")
    try:
        resolved = Path(normalized).resolve()
    except OSError as exc:
        raise PreflightError(f"{flag_name}: cannot resolve path {normalized!r}: {exc}") from exc
    if resolved == Path(resolved.anchor):
        raise PreflightError(f"{flag_name}: path must not resolve to filesystem root '/'")
    return normalized


def _parse_source_kinds(raw: Optional[str]) -> frozenset[str]:
    """Parse comma- or whitespace-separated enabled agent source kinds."""
    if not raw or not raw.strip():
        return frozenset()
    tokens = [tok for tok in re.split(r"[\s,]+", raw.strip()) if tok]
    unknown = sorted(set(tokens) - set(KNOWN_AGENT_SOURCE_KINDS))
    if unknown:
        raise PreflightError(
            f"--source-kinds: unknown source kind(s) {', '.join(unknown)}; "
            f"expected subset of {', '.join(KNOWN_AGENT_SOURCE_KINDS)}"
        )
    return frozenset(tokens)


def _yaml_quote(value: str) -> str:
    """Render a string as a YAML 1.1-safe double-quoted scalar without surrogate-pair corruption."""
    _validate_yaml_safe_text(value, "yaml-scalar")
    escaped: list[str] = ['"']
    for ch in value:
        code = ord(ch)
        if ch == "\\":
            escaped.append("\\\\")
        elif ch == '"':
            escaped.append('\\"')
        elif code > 0xFFFF:
            escaped.append(f"\\U{code:08x}")
        elif code >= 0x80:
            escaped.append(f"\\u{code:04x}")
        else:
            escaped.append(ch)
    escaped.append('"')
    return "".join(escaped)


def _yaml_bool(value: bool) -> str:
    return "true" if value else "false"


def render_sources_local_yaml(
    *,
    home_dir: str,
    enabled_kinds: frozenset[str],
    scan_root: str,
    approved_memory_dir: str,
    review_memory_dir: str,
    state_dir: str,
    db_path: str,
) -> str:
    """Render deterministic sources.local.yaml text matching loader.py schema."""
    roots = [
        ("approved-memory", "approved_memory", approved_memory_dir, True, True),
        ("review-memory", "review_memory", review_memory_dir, False, False),
        (
            "claude-auto-memory",
            "claude_auto_memory",
            f"{home_dir}/.claude/projects",
            False,
            "claude_auto_memory" in enabled_kinds,
        ),
        (
            "codex-rollout-summaries",
            "codex_rollout_summaries",
            f"{home_dir}/.codex/memories/rollout_summaries",
            False,
            "codex_rollout_summaries" in enabled_kinds,
        ),
        (
            "codex-raw-memories",
            "codex_raw_memories",
            f"{home_dir}/.codex/memories/raw_memories.md",
            False,
            "codex_raw_memories" in enabled_kinds,
        ),
    ]

    lines: list[str] = ["roots:"]
    for root_id, kind, path_str, canonical, required in roots:
        lines.extend(
            [
                f"  - source_root_id: {root_id}",
                f"    kind: {kind}",
                f"    path: {_yaml_quote(path_str)}",
                f"    canonical: {_yaml_bool(canonical)}",
                f"    required: {_yaml_bool(required)}",
            ]
        )

    lines.extend(
        [
            "",
            "scan_roots:",
            "  - scan_root_id: playground",
            f"    path: {_yaml_quote(scan_root)}",
            "    max_depth: 5",
            "    exclude_dirs:",
        ]
    )
    for exclude_name in EXCLUDE_DIRS:
        lines.append(f"      - {exclude_name}")
    lines.append("    follow_symlinks: false")

    lines.extend(
        [
            "",
            "discovered_sources:",
            "  - kind: superpowers_docs",
            "    scan_root_id: playground",
            "  - kind: remember_notes",
            "    scan_root_id: playground",
            "",
            "wake:",
            "  lock_wait_seconds: 10",
            "  stale_seconds: 60",
            "  guard_wait_ms: 50",
            "  spawn_timeout_seconds: 5",
            "  safety_margin_seconds: 30",
            "",
            "auto_hint:",
            '  mode: "off"',
            "  log_prompt_text: false",
            "",
            f"state_dir: {_yaml_quote(state_dir)}",
            f"db_path: {_yaml_quote(db_path)}",
            "",
        ]
    )
    return "\n".join(lines)


def _validate_output_target(output_path: Path) -> None:
    """Verify output_path is not a directory and has no file component in its parent chain."""
    if output_path.is_dir():
        raise PreflightError(f"--output: target path is a directory: {output_path}")
    for ancestor in output_path.parents:
        if ancestor.exists() and not ancestor.is_dir():
            raise PreflightError(f"--output: parent path is not a directory: {ancestor}")


def _fsync_dir(directory: Path) -> None:
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def _create_backup_file(target_path: Path, original_bytes: bytes) -> Path:
    """Atomically create <target>.bak.<epoch>[.<n>] containing original_bytes."""
    epoch = int(time.time())
    suffix_idx = 0
    while True:
        suffix = f".bak.{epoch}" if suffix_idx == 0 else f".bak.{epoch}.{suffix_idx}"
        backup_path = target_path.parent / f"{target_path.name}{suffix}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        try:
            fd = os.open(backup_path, flags, 0o600)
        except FileExistsError:
            suffix_idx += 1
            continue
        try:
            view = memoryview(original_bytes)
            written = 0
            while written < len(view):
                written += os.write(fd, view[written:])
            os.fsync(fd)
        finally:
            os.close(fd)
        _fsync_dir(backup_path.parent)
        return backup_path


def _atomic_write_bytes(target_path: Path, data: bytes, mode: int) -> None:
    """Write data to a sibling temp file, fsync, set mode, and atomically replace target_path."""
    parent = target_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=parent,
            prefix=f".{target_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, target_path)
        _fsync_dir(parent)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ac_sources_config.py",
        description="Generate or check sources.local.yaml for agent-context.",
    )
    parser.add_argument("--output", required=True, help="Target sources.local.yaml path")
    parser.add_argument("--home", required=True, help="Effective user HOME directory")
    parser.add_argument(
        "--source-kinds",
        default="",
        help="Comma- or whitespace-separated enabled agent source kinds",
    )
    parser.add_argument("--scan-root", default=None, help="Override scan root directory")
    parser.add_argument("--approved-memory-dir", default=None, help="Override approved_memory path")
    parser.add_argument("--review-memory-dir", default=None, help="Override review_memory path")
    parser.add_argument("--state-dir", default=None, help="Override state_dir path")
    parser.add_argument("--db-path", default=None, help="Override db_path path")

    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--check", action="store_true", help="Check target file status without writing")
    mode_group.add_argument("--apply", action="store_true", help="Apply configuration (default)")

    parser.add_argument("--dry-run", action="store_true", help="Preview action without modifying files")
    parser.add_argument("--backup", action="store_true", help="Backup conflicting target file before overwriting")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        output_str = _validate_abs_non_root_path(args.output, "--output")
        home_str = _validate_abs_non_root_path(args.home, "--home")
        enabled_kinds = _parse_source_kinds(args.source_kinds)

        scan_root = (
            _validate_abs_non_root_path(args.scan_root, "--scan-root")
            if args.scan_root is not None
            else f"{home_str}/playground"
        )
        approved_dir = (
            _validate_abs_non_root_path(args.approved_memory_dir, "--approved-memory-dir")
            if args.approved_memory_dir is not None
            else f"{home_str}/{DEFAULT_APPROVED_MEMORY_RELPATH}"
        )
        review_dir = (
            _validate_abs_non_root_path(args.review_memory_dir, "--review-memory-dir")
            if args.review_memory_dir is not None
            else f"{home_str}/{DEFAULT_REVIEW_MEMORY_RELPATH}"
        )
        state_dir = (
            _validate_abs_non_root_path(args.state_dir, "--state-dir")
            if args.state_dir is not None
            else f"{home_str}/.local/state/agent-context"
        )
        db_path = (
            _validate_abs_non_root_path(args.db_path, "--db-path")
            if args.db_path is not None
            else f"{state_dir}/index.db"
        )

        output_path = Path(output_str)
        _validate_output_target(output_path)
    except PreflightError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_PREFLIGHT

    rendered_text = render_sources_local_yaml(
        home_dir=home_str,
        enabled_kinds=enabled_kinds,
        scan_root=scan_root,
        approved_memory_dir=approved_dir,
        review_memory_dir=review_dir,
        state_dir=state_dir,
        db_path=db_path,
    )
    rendered_bytes = rendered_text.encode("utf-8")

    exists = output_path.exists()
    existing_bytes: Optional[bytes] = None
    if exists:
        try:
            existing_bytes = output_path.read_bytes()
        except OSError as exc:
            print(f"error: failed to read {output_path}: {exc}", file=sys.stderr)
            return EXIT_ERROR

    if args.check:
        if not exists:
            print("config-absent")
        elif existing_bytes == rendered_bytes:
            print("unchanged")
        else:
            print("conflict")
        return EXIT_OK

    if not exists:
        if not args.dry_run:
            _atomic_write_bytes(output_path, rendered_bytes, 0o600)
        print("created")
        return EXIT_OK

    if existing_bytes == rendered_bytes:
        print("unchanged")
        return EXIT_OK

    if not args.backup:
        print(
            f"error: existing {output_path} differs from expected config; re-run with --backup to overwrite",
            file=sys.stderr,
        )
        return EXIT_CONFLICT

    if not args.dry_run:
        assert existing_bytes is not None
        existing_mode = stat.S_IMODE(output_path.stat().st_mode)
        _create_backup_file(output_path, existing_bytes)
        _atomic_write_bytes(output_path, rendered_bytes, existing_mode)
    print("updated")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
