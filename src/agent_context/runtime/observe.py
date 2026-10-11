"""Read-only observed state (spec 6.7) and the shared DB-state / due-track decisions (C5, C21).

This module only ever reads: it takes neither the writer lock nor the guard lock, never
creates a directory, and opens the database through schema.open_reader (C19). A file whose
main image has no readable integer meta.schema_version is rejected by its immutable identity
check and leaves nothing next to it. A file that passes that check may still get -wal/-shm
from SQLite and later be classified "unrecognized" because its meta layout is incomplete; the
main file's bytes and mtime never change. It may import store.schema; importing the sync core
would make every hook pay for it.
"""
from __future__ import annotations

import os
import sqlite3
import stat
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from agent_context.runtime.pending import PendingSummary, pending_summary
from agent_context.runtime.status import (
    HEARTBEAT_STALE_SECONDS,
    StatusCorruptError,
    StatusFile,
    TrackName,
    TrackState,
    is_due,
    read_status,
)
from agent_context.runtime.statefiles import Clock, StateLayout
from agent_context.store import schema

if TYPE_CHECKING:
    from agent_context.config.models import AppConfig

DbState = Literal["missing", "ok", "older", "newer", "unrecognized"]
ObservedState = Literal["unavailable", "running", "failed", "requested", "clean"]


@dataclass(frozen=True)
class Observation:
    state: ObservedState
    reason: str | None
    status_generation: int | None


_UNAVAILABLE_REASON: dict[DbState, str] = {
    "missing": "no_index",
    "older": "schema_mismatch",
    "unrecognized": "schema_mismatch",
    "newer": "schema_newer",
}


def is_fatal(state: DbState) -> bool:
    return state in ("newer", "unrecognized")


def _path_state(db_path: Path) -> Literal["missing", "present", "unreadable"]:
    # os.stat rather than Path.exists(): exists() swallows PermissionError on 3.14 but raises
    # it on 3.13, and an unreadable path must never be mistaken for "no index yet".
    try:
        mode = os.stat(db_path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return "missing"
    except OSError:
        return "unreadable"
    # Opening a FIFO with sqlite would wait for a writer; anything that is not a regular file
    # cannot be our index and must not be opened. The check and the later open by path are two
    # steps: a regular file swapped for a FIFO in between still blocks (documented residual risk).
    return "present" if stat.S_ISREG(mode) else "unreadable"


def _probe_db(db_path: Path) -> tuple[DbState, int | None]:
    """Classify the database and, when it is ours and current, return its
    last_clean_generation from the same read-only connection. Never raises: anything odd at
    db_path is a DbState."""
    path_state = _path_state(db_path)
    if path_state != "present":
        return ("missing" if path_state == "missing" else "unrecognized"), None
    try:
        conn = schema.open_reader(db_path)
    except schema.SchemaMismatchError as exc:
        if exc.found is None:
            return "unrecognized", None
        return ("older" if exc.found < schema.SCHEMA_VERSION else "newer"), None
    except schema.JournalModeError:
        return "unrecognized", None
    except sqlite3.Error:
        # Lost a race with a deletion, or the path is unreadable; the second case must
        # never be mistaken for "no index yet" and rebuilt over.
        return ("missing" if _path_state(db_path) == "missing" else "unrecognized"), None
    try:
        return "ok", schema.read_meta(conn)["last_clean_generation"]
    except (sqlite3.Error, TypeError, KeyError):
        # Passed the identity check but is not our meta layout (a foreign file that happens
        # to carry a matching schema_version).
        return "unrecognized", None
    finally:
        conn.close()


def classify_db(db_path: Path) -> DbState:
    return _probe_db(db_path)[0]


def due_tracks(
    summary: PendingSummary, status: StatusFile | None, db_state: DbState, *, now: datetime,
) -> frozenset[TrackName]:
    """Which tracks have pending work AND are past their backoff deadline (C21). `status` is
    None when status.json is absent or unreadable: both tracks then count as due."""
    if is_fatal(db_state):
        return frozenset()
    # The running writer's own processing files are pending work to a census, but a worker
    # started for them could only time out on the lock. Only a stale heartbeat (recovery) lifts this.
    if writer_is_running(status, now):
        return frozenset()
    full_sync = status.full_sync if status is not None else TrackState.initial()
    incremental = status.incremental if status is not None else TrackState.initial()
    due: set[TrackName] = set()
    # Without a usable index every marker has to wait for a full sync, so it is full_sync work.
    needs_full_sync = summary.full_sync_work > 0 or (db_state != "ok" and summary.incremental_work > 0)
    if needs_full_sync and is_due(full_sync, now):
        due.add("full_sync")
    if db_state == "ok" and summary.incremental_work > 0 and is_due(incremental, now):
        due.add("incremental")
    return frozenset(due)


def writer_is_running(status: StatusFile | None, now: datetime) -> bool:
    """A writer that says it is running and has a fresh heartbeat. A stale heartbeat means the
    writer is gone and its leftovers are due for recovery."""
    return status is not None and status.state == "running" and not _heartbeat_is_stale(status, now)


def _heartbeat_is_stale(status: StatusFile, now: datetime) -> bool:
    assert status.heartbeat_at is not None
    # Compared as an absolute distance so a heartbeat stamped in the future (clock moved
    # back) cannot keep a dead worker looking alive.
    return abs(now - status.heartbeat_at) > timedelta(seconds=HEARTBEAT_STALE_SECONDS)


def observe(config: AppConfig, layout: StateLayout, *, clock: Clock) -> Observation:
    now = clock.now()
    try:
        status = read_status(layout)
        corrupt = False
    except StatusCorruptError:
        status, corrupt = None, True
    generation = status.status_generation if status is not None else None

    db_state, last_clean_generation = _probe_db(config.local.db_path)
    if db_state != "ok":
        return Observation("unavailable", _UNAVAILABLE_REASON[db_state], generation)
    if corrupt:
        return Observation("failed", "status_corrupt", None)
    if status is not None:
        if status.state == "running":
            if _heartbeat_is_stale(status, now):
                return Observation("failed", "stale_worker", generation)
            return Observation("running", None, generation)
        if status.full_sync.last_result in ("failed", "partial"):
            return Observation("failed", "full_sync_failed", generation)
        if status.incremental.last_result in ("failed", "partial"):
            return Observation("failed", "incremental_failed", generation)
    summary = pending_summary(layout)
    if summary.full_sync_work or summary.incremental_work:
        return Observation("requested", "reconcile_request" if summary.full_sync_work else "dirty_markers", generation)
    if last_clean_generation is None:
        return Observation("requested", "never_reconciled", generation)
    return Observation("clean", None, generation)


def notice_key(observation: Observation) -> tuple[int | None, str, str | None]:
    return (observation.status_generation, observation.state, observation.reason)
