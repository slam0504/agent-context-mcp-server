#!/usr/bin/env python3
"""Safely install, inspect, and remove the managed Pi agent-context extension.

Compatible with Python 3.9+ stdlib (`python3 -B -I`).
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Sequence, Tuple

MANAGED_MARKER = "// managed-by: agent-context"
_FILE_MODE = 0o600
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_PREFLIGHT = 3


class ApplyPiHooksError(Exception):
    """Raised when the Pi extension cannot be validated, rendered, or modified safely."""

    def __init__(self, message: str, exit_code: int = EXIT_ERROR) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def _default_template_path(ac_root: Optional[Path]) -> Path:
    if ac_root is not None:
        return ac_root / "hooks" / "pi" / "agent-context-sync.ts"
    return Path(__file__).resolve().parent.parent / "hooks" / "pi" / "agent-context-sync.ts"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="apply_pi_hooks",
        description="Install, check status, or remove the managed Pi agent-context extension.",
    )
    parser.add_argument(
        "--extension-path",
        type=Path,
        required=True,
        help="Target path for Pi extension (e.g. ~/.pi/agent/extensions/agent-context-sync.ts)",
    )
    parser.add_argument("--ac-python", type=Path, default=None, help="Path to agent-context Python executable")
    parser.add_argument("--ac-root", type=Path, default=None, help="Path to agent-context repository root")
    parser.add_argument("--config-dir", type=Path, default=None, help="Path to agent-context config directory")
    parser.add_argument("--local-config", type=Path, default=None, help="Path to sources.local.yaml")
    parser.add_argument("--template", type=Path, default=None, help="Optional override path to extension template")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without writing files or backups")
    parser.add_argument("--backup", action="store_true", help="Back up existing managed file before modifying/removing")
    parser.add_argument("--status", action="store_true", help="Inspect extension status (read-only)")
    parser.add_argument("--check", action="store_true", help="Inspect extension for uninstall (read-only)")
    parser.add_argument("--remove", action="store_true", help="Remove managed extension file")
    return parser


def render_extension(
    *,
    template_path: Path,
    ac_python: Path,
    ac_root: Path,
    config_dir: Path,
    local_config: Path,
) -> bytes:
    if not template_path.is_file():
        raise ApplyPiHooksError(f"Pi extension template not found: {template_path}", EXIT_PREFLIGHT)
    try:
        raw = template_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ApplyPiHooksError(f"failed to read template {template_path}: {exc}", EXIT_ERROR) from exc

    pythonpath = str(ac_root / "src")
    rendered = (
        raw.replace("__AC_PYTHON__", json.dumps(str(ac_python), ensure_ascii=False))
        .replace("__AC_PYTHONPATH__", json.dumps(pythonpath, ensure_ascii=False))
        .replace("__AC_CONFIG_DIR__", json.dumps(str(config_dir), ensure_ascii=False))
        .replace("__AC_LOCAL_CONFIG__", json.dumps(str(local_config), ensure_ascii=False))
    )
    first_line = rendered.splitlines()[0].strip() if rendered.splitlines() else ""
    if first_line != MANAGED_MARKER:
        raise ApplyPiHooksError(
            f"template {template_path} must start with '{MANAGED_MARKER}'",
            EXIT_ERROR,
        )
    if not rendered.endswith("\n"):
        rendered += "\n"
    return rendered.encode("utf-8")


def _is_managed_bytes(data: bytes) -> bool:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    lines = text.splitlines()
    if not lines:
        return False
    return lines[0].strip() == MANAGED_MARKER


def _read_existing(target: Path) -> Tuple[bool, Optional[bytes]]:
    if target.is_dir():
        raise ApplyPiHooksError(f"{target}: target is a directory", EXIT_PREFLIGHT)
    if not target.exists():
        if target.is_symlink():
            raise ApplyPiHooksError(f"{target}: target is a dangling symlink", EXIT_PREFLIGHT)
        return False, None
    try:
        return True, target.read_bytes()
    except OSError as exc:
        raise ApplyPiHooksError(f"{target}: failed to read: {exc}", EXIT_PREFLIGHT) from exc


def _atomic_write_bytes(target: Path, data: bytes) -> None:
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


def _next_backup_path(target: Path, *, sep: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate = target.parent / f"{target.name}.bak{sep}{stamp}"
    counter = 1
    while candidate.exists():
        candidate = target.parent / f"{target.name}.bak{sep}{stamp}{sep}{counter}"
        counter += 1
    return candidate


def apply_pi_extension(
    *,
    extension_path: Path,
    ac_python: Path,
    ac_root: Path,
    config_dir: Path,
    local_config: Path,
    template_path: Optional[Path] = None,
    dry_run: bool = False,
    backup: bool = False,
) -> Tuple[str, Optional[Path]]:
    tpl = template_path or _default_template_path(ac_root)
    rendered = render_extension(
        template_path=tpl,
        ac_python=ac_python,
        ac_root=ac_root,
        config_dir=config_dir,
        local_config=local_config,
    )
    exists, existing_bytes = _read_existing(extension_path)
    if exists and existing_bytes is not None:
        if not _is_managed_bytes(existing_bytes):
            raise ApplyPiHooksError(
                f"{extension_path}: refusing to overwrite user-owned file "
                f"(missing '{MANAGED_MARKER}' header)",
                EXIT_PREFLIGHT,
            )
        if existing_bytes == rendered:
            if not dry_run and stat.S_IMODE(extension_path.stat().st_mode) != _FILE_MODE:
                os.chmod(extension_path, _FILE_MODE)
            return "unchanged", None

    if dry_run:
        return "would-update", None

    backup_path: Optional[Path] = None
    if exists and existing_bytes is not None and backup:
        backup_path = _next_backup_path(extension_path, sep="-")
        _atomic_write_bytes(backup_path, existing_bytes)

    _atomic_write_bytes(extension_path, rendered)
    return "updated", backup_path


def status_pi_extension(
    *,
    extension_path: Path,
    ac_python: Optional[Path],
    ac_root: Optional[Path],
    config_dir: Optional[Path],
    local_config: Optional[Path],
    template_path: Optional[Path] = None,
) -> Tuple[str, int]:
    if extension_path.is_dir():
        return "invalid", EXIT_PREFLIGHT
    if not extension_path.exists():
        if extension_path.is_symlink():
            return "invalid", EXIT_PREFLIGHT
        return "absent", EXIT_OK
    try:
        existing_bytes = extension_path.read_bytes()
    except OSError:
        return "invalid", EXIT_PREFLIGHT
    if not _is_managed_bytes(existing_bytes):
        return "conflict", EXIT_OK

    if ac_python is not None and ac_root is not None and config_dir is not None and local_config is not None:
        tpl = template_path or _default_template_path(ac_root)
        try:
            rendered = render_extension(
                template_path=tpl,
                ac_python=ac_python,
                ac_root=ac_root,
                config_dir=config_dir,
                local_config=local_config,
            )
        except ApplyPiHooksError:
            return "invalid", EXIT_PREFLIGHT
        if existing_bytes == rendered:
            return "unchanged", EXIT_OK
        return "outdated", EXIT_OK
    return "unchanged", EXIT_OK


def check_remove_pi_extension(extension_path: Path) -> str:
    exists, existing_bytes = _read_existing(extension_path)
    if not exists or existing_bytes is None:
        return "absent"
    if not _is_managed_bytes(existing_bytes):
        raise ApplyPiHooksError(
            f"{extension_path}: refusing to remove user-owned file "
            f"(missing '{MANAGED_MARKER}' header)",
            EXIT_PREFLIGHT,
        )
    return "would-remove"


def remove_pi_extension(
    extension_path: Path,
    *,
    dry_run: bool = False,
    backup: bool = False,
) -> Tuple[str, Optional[Path]]:
    exists, existing_bytes = _read_existing(extension_path)
    if not exists or existing_bytes is None:
        return "absent", None
    if not _is_managed_bytes(existing_bytes):
        raise ApplyPiHooksError(
            f"{extension_path}: refusing to remove user-owned file "
            f"(missing '{MANAGED_MARKER}' header)",
            EXIT_PREFLIGHT,
        )
    if dry_run:
        return "would-remove", None

    backup_path: Optional[Path] = None
    if backup:
        backup_path = _next_backup_path(extension_path, sep=".")
        _atomic_write_bytes(backup_path, existing_bytes)

    extension_path.unlink()
    return "removed", backup_path


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    modes = sum(bool(x) for x in (args.status, args.check, args.remove))
    if modes > 1:
        print("apply_pi_hooks: --status, --check, and --remove are mutually exclusive", file=sys.stderr)
        return EXIT_USAGE

    try:
        if args.status:
            state, code = status_pi_extension(
                extension_path=args.extension_path,
                ac_python=args.ac_python,
                ac_root=args.ac_root,
                config_dir=args.config_dir,
                local_config=args.local_config,
                template_path=args.template,
            )
            print(state)
            return code

        if args.check:
            state = check_remove_pi_extension(args.extension_path)
            print(state)
            return EXIT_OK

        if args.remove:
            state, _backup_path = remove_pi_extension(
                args.extension_path,
                dry_run=args.dry_run,
                backup=args.backup,
            )
            print(state)
            return EXIT_OK

        if (
            args.ac_python is None
            or args.ac_root is None
            or args.config_dir is None
            or args.local_config is None
        ):
            print(
                "apply_pi_hooks: --ac-python, --ac-root, --config-dir, and --local-config are required",
                file=sys.stderr,
            )
            return EXIT_USAGE

        state, backup_path = apply_pi_extension(
            extension_path=args.extension_path,
            ac_python=args.ac_python,
            ac_root=args.ac_root,
            config_dir=args.config_dir,
            local_config=args.local_config,
            template_path=args.template,
            dry_run=args.dry_run,
            backup=args.backup,
        )
        msg = f"apply_pi_hooks: {state} {args.extension_path}"
        if backup_path is not None:
            msg += f" (backup: {backup_path})"
        print(msg)
        return EXIT_OK
    except (ApplyPiHooksError, OSError) as exc:
        code = exc.exit_code if isinstance(exc, ApplyPiHooksError) else EXIT_ERROR
        print(f"apply_pi_hooks: {exc}", file=sys.stderr)
        return code


if __name__ == "__main__":
    raise SystemExit(main())
