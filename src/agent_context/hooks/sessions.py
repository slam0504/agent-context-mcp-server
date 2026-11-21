"""Per-session "already shown" markers for the UserPromptSubmit hook (Plan 4 D12, D13, D21).

A session is a directory `state/sessions/<sha256(session_id)>/` with `hints/` and `notices/`
inside. The directory inode is the session generation: a claim keeps an open directory fd and
creates and revokes its marker through that fd, so a revoke that arrives after compact or TTL
pruning renamed the directory away only touches the old generation.

This module is on the hook path: it must stay stdlib plus the light runtime modules, and it
must never import the coordinator (only the coordinator calls into it).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
from datetime import datetime
from pathlib import Path

from agent_context.runtime.statefiles import SYSTEM_CLOCK, StateLayout
from agent_context.runtime.worklog import log_event

SESSION_DIR_TTL_SECONDS = 7 * 24 * 3600

_SESSION_NAME = re.compile(r"[0-9a-f]{64}")
_TRASH_PREFIX = ".trash-"
_DIR_MODE = 0o700
_MARKER_MODE = 0o600


def sessions_root(layout: StateLayout) -> Path:
    return layout.root / "sessions"


def session_dir(layout: StateLayout, session_id: str) -> Path:
    digest = hashlib.sha256(session_id.encode("utf-8", errors="surrogatepass")).hexdigest()
    return sessions_root(layout) / digest


def hint_key(source_root_id: str, relative_path: str, content_hash: str) -> str:
    payload = json.dumps([source_root_id, relative_path, content_hash], ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8", errors="surrogatepass")).hexdigest()


def notice_marker_key(key: tuple[int | None, str, str | None]) -> str:
    return hashlib.sha256(json.dumps(list(key)).encode("utf-8", errors="surrogatepass")).hexdigest()


class Claim:
    """One created marker plus the directory fd it was created through (D21). Mutable and not
    thread-safe: at any moment exactly one party holds it. Both ways out set `_dir_fd` to None
    before touching the fd, so a second call can never act on a reused fd number. There is
    deliberately no __del__: closing at GC time could close somebody else's fd."""

    def __init__(self, name: str, dir_fd: int) -> None:
        self._name = name
        self._dir_fd: int | None = dir_fd

    @property
    def name(self) -> str:
        return self._name

    @property
    def closed(self) -> bool:
        return self._dir_fd is None

    def release(self) -> None:
        """Revoke: delete the marker through the held fd (a missing one is fine), then close."""
        fd, self._dir_fd = self._dir_fd, None
        if fd is None:
            return
        try:
            os.unlink(self._name, dir_fd=fd)
        except FileNotFoundError:
            pass
        finally:
            os.close(fd)

    def keep(self) -> None:
        """Output succeeded: leave the marker in place and only close the fd."""
        fd, self._dir_fd = self._dir_fd, None
        if fd is not None:
            os.close(fd)


def _between_claim_steps(step: str) -> None:
    """Test seam, a no-op in production. Tests monkeypatch it to run code at a fixed point of
    claim(): `after_mkdir` (directories exist, not yet opened), `after_dir_open` (fd held,
    marker not yet created)."""


def _claim(layout: StateLayout, session_id: str, kind: str, key: str) -> Claim | None:
    name = f"{key}.seen"
    target = session_dir(layout, session_id) / kind
    for attempt in range(2):
        try:
            sessions_root(layout).mkdir(mode=_DIR_MODE, parents=True, exist_ok=True)
            session_dir(layout, session_id).mkdir(mode=_DIR_MODE, exist_ok=True)
            target.mkdir(mode=_DIR_MODE, exist_ok=True)
            _between_claim_steps("after_mkdir")
            dir_fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY)
        except FileNotFoundError:
            continue  # the generation was renamed or removed under us; try once more
        except OSError as exc:
            log_event(layout, SYSTEM_CLOCK, f"session marker: cannot open {kind} directory: {exc!r}")
            return None
        try:
            _between_claim_steps("after_dir_open")
            os.close(os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, _MARKER_MODE, dir_fd=dir_fd))
        except FileExistsError:
            os.close(dir_fd)
            return None
        except FileNotFoundError:
            os.close(dir_fd)
            continue
        except BaseException as exc:
            os.close(dir_fd)
            if isinstance(exc, OSError):
                log_event(layout, SYSTEM_CLOCK, f"session marker: cannot create marker: {exc!r}")
                return None
            raise
        return Claim(name, dir_fd)
    log_event(layout, SYSTEM_CLOCK, f"session marker: the {kind} directory kept disappearing, giving up")
    return None


def claim_hint(layout: StateLayout, session_id: str, key: str) -> Claim | None:
    return _claim(layout, session_id, "hints", key)


def claim_notice(layout: StateLayout, session_id: str, key: str) -> Claim | None:
    return _claim(layout, session_id, "notices", key)


def touch_session(layout: StateLayout, session_id: str, *, now: datetime) -> None:
    """D12: an active session stays alive. Never creates the directory."""
    stamp = now.timestamp()
    try:
        os.utime(session_dir(layout, session_id), (stamp, stamp))
    except FileNotFoundError:
        pass


def _trash(path: Path) -> bool:
    """Rename `path` out of the way and delete it. False when it was already gone."""
    trash = path.parent / f"{_TRASH_PREFIX}{secrets.token_hex(8)}"
    try:
        os.rename(path, trash)
    except FileNotFoundError:
        return False
    shutil.rmtree(trash, ignore_errors=True)
    return True


def reset_session(layout: StateLayout, session_id: str) -> None:
    _trash(session_dir(layout, session_id))


def _latest_mtime(directory: Path) -> float:
    latest = directory.stat().st_mtime
    for child in ("hints", "notices"):
        try:
            latest = max(latest, (directory / child).stat().st_mtime)
        except FileNotFoundError:
            pass
    return latest


def prune_sessions(layout: StateLayout, *, now: datetime, ttl_seconds: int = SESSION_DIR_TTL_SECONDS) -> int:
    """Delete session generations whose newest mtime (directory, hints/, notices/) is older than
    `now - ttl_seconds`, plus any `.trash-*` left by an interrupted delete. Returns how many
    directories were removed (expired sessions and leftover trash). Other names are left alone."""
    root = sessions_root(layout)
    try:
        entries = sorted(os.listdir(root))
    except FileNotFoundError:
        return 0
    cutoff = now.timestamp() - ttl_seconds
    removed = 0
    for entry in entries:
        path = root / entry
        if path.is_symlink() or not path.is_dir():
            continue
        if entry.startswith(_TRASH_PREFIX):
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
        elif _SESSION_NAME.fullmatch(entry):
            try:
                expired = _latest_mtime(path) < cutoff
            except FileNotFoundError:
                continue
            if expired and _trash(path):
                removed += 1
    return removed
