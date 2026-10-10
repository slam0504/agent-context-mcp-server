"""Launchers: the only functions a hook calls (spec 6.2, 6.9; Plan 4 wires them to Claude Code).

A launcher writes its marker or request, asks "is anything due?", wakes at most one detached
worker and returns. It takes no writer lock, runs no sync core, prints nothing, and swallows
every exception into the capped log: a hook must never fail or pollute stdout. It is also
import-light -- sync core, pipeline and adapters are never loaded here (spec 6.2 step 2); the
test_launch_import_weight test pins that.
"""
from __future__ import annotations

from collections.abc import Sequence
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from agent_context.ownership.slug import canonical_path
from agent_context.runtime.observe import classify_db, is_fatal
from agent_context.runtime.pending import create_request, new_marker, pending_request_covers, write_marker
from agent_context.runtime.statefiles import SYSTEM_CLOCK, Clock, StateLayout
from agent_context.runtime.trigger import ensure_full_sync_request, wake_if_due
from agent_context.runtime.wake import LaunchOutcome, Spawner
from agent_context.runtime.worker import spawn_detached
from agent_context.runtime.worklog import log_event

if TYPE_CHECKING:
    from agent_context.config.models import AppConfig


def _resolve(path: Path) -> Path | None:
    """The canonical spelling of a path that may not exist yet: the nearest existing ancestor
    is canonicalized and the missing tail re-attached. It is the same rule as the sync core's
    _resolve_target_path, repeated here because importing that module would load the whole
    core into every hook; a test pins the two together."""
    current = path
    missing: list[str] = []
    while True:
        try:
            current.lstat()
            break
        except OSError:
            parent = current.parent
            if parent == current:
                return None
            missing.append(current.name)
            current = parent
    try:
        resolved = canonical_path(current, strict=True)
    except OSError:
        return None
    for segment in reversed(missing):
        resolved = resolved / segment
    return resolved


def prefilter_path(config: AppConfig, raw_path: Path, cwd: Path) -> Path | None:
    """Spec 6.2 step 2: the canonical absolute path when it lies under a configured source
    root or scan root, else None. Whitelists, excludes and document identities are the sync
    core's business, not a hook's."""
    resolved = _resolve(raw_path if raw_path.is_absolute() else cwd / raw_path)
    if resolved is None:
        return None
    roots = [root.path for root in config.local.roots] + [scan.path for scan in config.local.scan_roots]
    for root in roots:
        canonical_root = canonical_path(root, strict=False)
        if resolved == canonical_root or canonical_root in resolved.parents:
            return resolved
    return None


def record_paths(
    config: AppConfig, layout: StateLayout, raw_paths: Sequence[Path], *, cwd: Path, reason: str, tool: str | None,
    clock: Clock,
) -> list[Path]:
    """Writes one marker per path that passes the prefilter; returns those canonical paths.
    A path that cannot even be named in a marker (a NUL byte, or bytes that are not valid
    UTF-8, which the key hash needs) is logged and skipped so it cannot cost the other paths
    their markers. A failure to write a marker is an OSError and propagates."""
    written: list[Path] = []
    for raw_path in raw_paths:
        try:
            path = prefilter_path(config, Path(raw_path), cwd)
            if path is None:
                continue
            write_marker(layout, new_marker(path, reason=reason, tool=tool, clock=clock))
        except ValueError as exc:
            log_event(layout, clock, f"skipping a path that cannot be recorded: {exc!r}")
            continue
        written.append(path)
    return written


def _spawner(layout: StateLayout, spawner: Spawner | None) -> Spawner:
    return spawner if spawner is not None else spawn_detached((), layout)


def launch_post_tool_use(
    config: AppConfig, paths: Sequence[Path], *, cwd: Path, tool: str | None, spawner: Spawner | None = None,
    clock: Clock = SYSTEM_CLOCK,
) -> LaunchOutcome | None:
    """Spec 6.2 steps 2-5. `spawner=None` starts the real detached worker with the default
    configuration paths; a caller with non-default paths builds one with spawn_detached()."""
    layout = StateLayout.for_config(config)
    try:
        layout.ensure_dirs()
        written = record_paths(config, layout, paths, cwd=cwd, reason="post_tool_use", tool=tool, clock=clock)
        if not written:
            return None
        db_state = classify_db(config.local.db_path)
        if is_fatal(db_state):
            return None
        ensure_full_sync_request(layout, db_state, clock)
        return wake_if_due(config, layout, _spawner(layout, spawner), clock=clock, log=partial(log_event, layout, clock))
    except Exception as exc:
        log_event(layout, clock, f"launch_post_tool_use failed: {exc!r}")
        return None


def launch_session_start(
    config: AppConfig, *, reasons: Sequence[str] = ("session_start",), spawner: Spawner | None = None,
    clock: Clock = SYSTEM_CLOCK,
) -> LaunchOutcome | None:
    """Spec 6.9 steps 1-2: make sure a pending request covers a full-scope reconcile (create
    one unless requests/pending/ already holds a covering request; one a writer is processing
    does not count, so a new signal is never lost); wake a worker if the index is usable and
    the full-sync track is past its backoff. On a fatal index the request waits for the
    repair, and nobody is woken. Two SessionStarts racing may both create one: harmless, the
    writer merges them."""
    layout = StateLayout.for_config(config)
    try:
        layout.ensure_dirs()
        if not pending_request_covers(layout, "reconcile"):
            create_request(layout, operation="reconcile", scope="all", sources=(), reasons=tuple(reasons), clock=clock)
        return wake_if_due(config, layout, _spawner(layout, spawner), clock=clock, log=partial(log_event, layout, clock))
    except Exception as exc:
        log_event(layout, clock, f"launch_session_start failed: {exc!r}")
        return None


def wake_if_pending(
    config: AppConfig, *, spawner: Spawner | None = None, clock: Clock = SYSTEM_CLOCK,
) -> LaunchOutcome | None:
    """For UserPromptSubmit (spec 7.6): writes no marker or request, only wakes a worker when
    pending work is due."""
    layout = StateLayout.for_config(config)
    try:
        return wake_if_due(config, layout, _spawner(layout, spawner), clock=clock, log=partial(log_event, layout, clock))
    except Exception as exc:
        log_event(layout, clock, f"wake_if_pending failed: {exc!r}")
        return None
