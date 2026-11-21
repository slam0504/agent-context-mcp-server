"""The one writer: takes the writer lease, recovers, claims, runs the sync core, records the
two tracks and releases (spec 5.5, 6.3, 6.4, 6.6-6.8). Every other entry point -- the manual
CLI commands and the detached worker -- is a thin caller of run_writer().

One run is: (manual commands) check sources, publish own request -> lock -> release own wake
token -> read status (a corrupt one is repaired first) -> recover leftovers -> classify the DB,
census pending work -> one of three exclusive branches (A manual index on an unusable DB,
B fatal DB accounting, C the normal run) -> unlock -> re-check and maybe wake a worker.
"""
from __future__ import annotations

import math
import threading
import traceback
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Literal

from agent_context.config.models import AppConfig
from agent_context.hooks.sessions import prune_sessions
from agent_context.hooks.shadowlog import prune_shadow_logs
from agent_context.ownership.identity import RepoIdentityCollisionError
from agent_context.pipeline import DuplicateSourceRootIdError, plan_run
from agent_context.runtime.observe import DbState, classify_db, is_fatal
from agent_context.runtime.pending import (
    Disposition,
    FullSyncVerdict,
    MergedRequest,
    PendingSummary,
    UnknownProcessing,
    apply_dispositions,
    claim,
    create_request,
    decide,
    merge_claimed,
    new_run_id,
    pending_summary,
    recover_orphans,
    synthesize_full_sync,
)
from agent_context.runtime.statefiles import SYSTEM_CLOCK, Clock, StateLayout
from agent_context.runtime.status import (
    HEARTBEAT_INTERVAL_SECONDS,
    StatusCorruptError,
    StatusFile,
    StatusUnreadableError,
    TrackOutcome,
    is_due,
    read_status,
    read_status_lenient,
    record_track_outcome,
    write_status,
)
from agent_context.runtime.trigger import ensure_full_sync_request, wake_if_due
from agent_context.runtime.wake import LaunchOutcome, Spawner, release_own_token
from agent_context.runtime.worklog import log_event
from agent_context.store.lock import WriterLease, WriterLock, WriterLockBusy
from agent_context.store.sync import (
    ReasonCode,
    RunOutcome,
    RunResult,
    index_marker_paths_locked,
    rebuild_locked,
    reconcile_locked,
)

RunKind = Literal["worker", "manual_reconcile", "manual_rebuild", "manual_index"]
CoordinatorReason = ReasonCode | Literal["backoff", "state_write_failed", "state_io_failed", "internal_error"]
StageState = Literal["ran", "skipped_backoff", "skipped_unavailable", "not_needed"]
Log = Callable[[str], None]

HEARTBEAT_THREAD_NAME = "agent-context-heartbeat"
_KINDS = ("worker", "manual_reconcile", "manual_rebuild", "manual_index")
_FINISHED = ("succeeded", "completed_with_errors")
_UNAVAILABLE_REASON: dict[str, ReasonCode] = {
    "missing": "no_index", "older": "schema_mismatch", "unrecognized": "schema_mismatch", "newer": "schema_newer",
}


@dataclass(frozen=True)
class RunRequest:
    kind: RunKind
    sources: tuple[str, ...] | None = None
    ignore_backoff: bool = False
    wait_seconds: float = 0.0
    token_id: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in _KINDS:
            raise ValueError(f"unknown run kind {self.kind!r}")
        if self.ignore_backoff and self.kind not in ("manual_reconcile", "manual_rebuild"):
            raise ValueError("ignore_backoff is only valid for manual reconcile / rebuild")
        if self.sources is not None and (self.kind != "manual_reconcile" or not self.sources):
            raise ValueError("sources must be a non-empty tuple and only valid for manual reconcile")
        if self.token_id is not None and self.kind != "worker":
            raise ValueError("token_id belongs to a detached worker")
        if not math.isfinite(self.wait_seconds) or self.wait_seconds < 0:
            raise ValueError(f"wait_seconds must be a finite number >= 0, got {self.wait_seconds!r}")


@dataclass(frozen=True)
class CoordinatorResult:
    outcome: RunOutcome
    reason_code: CoordinatorReason | None
    full_sync: RunResult | None
    incremental: RunResult | None
    next_retry_after: datetime | None
    launch: LaunchOutcome | None
    status_write_failed: Literal["initial", "final"] | None
    disposition_failed: bool
    message: str | None = None


@dataclass(frozen=True)
class Eligibility:
    full_sync: bool
    incremental: bool


@dataclass(frozen=True)
class ClaimArgs:
    claim_requests: bool
    full_scope: bool
    sources: frozenset[str] | None
    allow_rebuild: bool
    claim_markers: bool


@dataclass(frozen=True)
class Stage:
    state: StageState
    result: RunResult | None = None
    reason: CoordinatorReason | None = None


_NOT_NEEDED = Stage("not_needed")
_SKIPPED_BACKOFF = Stage("skipped_backoff")


def unavailable_reason(db_state: DbState) -> ReasonCode:
    return _UNAVAILABLE_REASON[db_state]


def eligibility(
    kind: RunKind, db_state: DbState, status: StatusFile, summary: PendingSummary, *,
    sources: tuple[str, ...] | None, ignore_backoff: bool, now: datetime,
) -> tuple[Eligibility, ClaimArgs]:
    """The C21 claim matrix. Fatal DBs never get here (branch B); manual_index on a DB that
    is not ok is branch A. `incremental` already includes "the marker phase can only follow a
    full sync when there is no usable index"."""
    if is_fatal(db_state):
        raise ValueError("a fatal DB has no claim eligibility")
    nothing = (Eligibility(False, False), ClaimArgs(False, False, None, False, False))
    ready = db_state == "ok"
    full_due = ignore_backoff or is_due(status.full_sync, now)
    incremental_due = ignore_backoff or is_due(status.incremental, now)

    if kind == "manual_index":
        if not ready:
            return nothing
        return Eligibility(False, incremental_due), ClaimArgs(False, False, None, False, incremental_due)

    if kind == "worker":
        has_work = summary.full_sync_work > 0 or (not ready and summary.incremental_work > 0)
        full = full_due and has_work
    elif kind == "manual_rebuild":
        full = full_due
    elif sources is not None:
        if not ready:
            return nothing
        return (
            Eligibility(full_due, incremental_due),
            ClaimArgs(full_due, False, frozenset(sources), False, full_due or incremental_due),
        )
    else:
        full = full_due
    incremental = incremental_due and (ready or full)
    allow_rebuild = kind != "manual_reconcile" or not ready
    return Eligibility(full, incremental), ClaimArgs(full, True, None, allow_rebuild, full or incremental)


def to_track_outcome(result: RunResult, *, merged: MergedRequest | None) -> TrackOutcome:
    """The only place a RunResult becomes the runtime's snapshot. A `deferred` from inside the
    lease (C6) is a failure of the track that put work back. `full_scope` comes from the work
    actually merged (scope == all), never from what the run was allowed to claim."""
    outcome = "failed" if result.outcome == "deferred" else result.outcome
    full_scope = merged is not None and merged.scope == "all"
    return TrackOutcome(outcome, result.reason_code, result.message, result.failed_sources, full_scope)


def combine(kind: RunKind, full: Stage, marker: Stage) -> tuple[RunOutcome, CoordinatorReason | None]:
    """C16: the first matching row of the outcome table."""
    stages = (full, marker)
    ran = [stage for stage in stages if stage.state == "ran"]
    for wanted in ("failed", "partial"):
        for stage in ran:
            if stage.result.outcome == wanted:
                return wanted, stage.result.reason_code
    for stage in ran:
        if stage.result.outcome == "deferred":
            return "deferred", stage.result.reason_code
    main = {"manual_reconcile": full, "manual_rebuild": full, "manual_index": marker}.get(kind)
    if main is not None and main.state == "skipped_unavailable":
        return "deferred", main.reason
    if main is not None and main.state == "skipped_backoff":
        return "deferred", "backoff"
    for wanted in ("completed_with_errors", "succeeded"):
        if any(stage.result.outcome == wanted for stage in ran):
            return wanted, None
    for stage in stages:
        if stage.state == "skipped_unavailable":
            return "deferred", stage.reason
    if any(stage.state == "skipped_backoff" for stage in stages):
        return "deferred", "backoff"
    return "succeeded", None


@dataclass(frozen=True)
class _Locked:
    result: CoordinatorResult
    recheck: bool


class _StatusWriter:
    """Every status write of this process goes through one mutex (C3), so the heartbeat
    thread and the coordinator can never interleave inside write_status()."""

    def __init__(self, layout: StateLayout) -> None:
        self._layout = layout
        self._mutex = threading.Lock()

    def write(self, status: StatusFile) -> None:
        with self._mutex:
            write_status(self._layout, status)


class _Heartbeat:
    def __init__(self, writer: _StatusWriter, running: StatusFile, clock: Clock, log: Log) -> None:
        self._writer = writer
        self._running = running
        self._clock = clock
        self._log = log
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name=HEARTBEAT_THREAD_NAME, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        """Set, then join: once this returns no heartbeat write is running or can start, so
        the final idle status can never be overwritten by a late one."""
        self._stop.set()
        self._thread.join()

    def _loop(self) -> None:
        while not self._stop.wait(HEARTBEAT_INTERVAL_SECONDS):
            try:
                self._writer.write(replace(self._running, heartbeat_at=self._clock.now()))
            except Exception as exc:
                self._log(f"heartbeat write failed: {exc!r}")


def _failure(
    reason: CoordinatorReason, *, write_failed: Literal["initial", "final"] | None = None, message: str | None = None,
) -> CoordinatorResult:
    return CoordinatorResult("failed", reason, None, None, None, None, write_failed, False, message)


def _io_failure(message: str) -> CoordinatorResult:
    """Any state-directory I/O failure that is not a failed status write (C16 R3): nothing ran,
    nothing is woken, and status_write_failed stays null because no status write failed."""
    return _failure("state_io_failed", message=message)


def _initial_write_failure(message: str) -> CoordinatorResult:
    return _failure("state_write_failed", write_failed="initial", message=message)


def _earliest_retry(status: StatusFile, now: datetime) -> datetime | None:
    waiting = [
        track.next_retry_after for track in (status.full_sync, status.incremental)
        if track.next_retry_after is not None and not is_due(track, now)
    ]
    return min(waiting) if waiting else None


def _fatal_message(config: AppConfig, db_state: DbState) -> str | None:
    db_path = config.local.db_path.absolute()
    if db_state == "newer":
        return (
            f"{db_path} was written by a newer agent-context and is never downgraded; upgrade this tool, or "
            "once you have confirmed the file can go, remove it by hand and run rebuild"
        )
    if db_state == "unrecognized":
        return (
            f"cannot confirm that {db_path} is an index created by this tool (its schema version cannot be "
            "read, or it is not in WAL journal mode); once you have confirmed that, remove the file by hand "
            "and run rebuild"
        )
    return None


def _pick_message(*stages: Stage) -> str | None:
    for stage in stages:
        if stage.result is not None and stage.result.message is not None:
            return stage.result.message
    return None


def _create_manual_request(layout: StateLayout, request: RunRequest, clock: Clock) -> None:
    if request.kind == "manual_rebuild":
        create_request(layout, operation="rebuild", scope="all", sources=(), reasons=("manual",), clock=clock)
        return
    sources = request.sources or ()
    create_request(
        layout, operation="reconcile", scope="sources" if sources else "all", sources=sources, reasons=("manual",),
        clock=clock,
    )


def _known_source_ids(config: AppConfig) -> frozenset[str]:
    return frozenset(plan.source_root_id for plan in plan_run(config).sources)


def _refuse_unknown_sources(config: AppConfig, sources: tuple[str, ...]) -> CoordinatorResult | None:
    """`reconcile --source` is checked against the CURRENT configuration (static roots plus
    what discovery finds now) before anything is published: a typo must not leave a request
    behind. Discovery can still change before the run, and a stored request can outlive its
    sources; both are handled by the core skipping unknown ids (see _branch_c)."""
    try:
        known = _known_source_ids(config)
    except (DuplicateSourceRootIdError, RepoIdentityCollisionError) as exc:
        return _failure("identity_collision", message=str(exc))
    unknown = sorted(set(sources) - known)
    if unknown:
        return _failure("config_error", message=f"unknown source_root_id(s) requested: {unknown}")
    return None


def state_not_recorded(result: CoordinatorResult) -> bool:
    """C24: a run that could not leave its outcome in the state directory -- a state I/O failure,
    a status write that failed, or dispositions that could not all be applied -- will fail the
    same way on the next trigger, so a detached worker follows it with a wake cooldown."""
    return (
        result.reason_code == "state_io_failed" or result.status_write_failed is not None or result.disposition_failed
    )


def _release_token(layout: StateLayout, token_id: str, log: Log) -> None:
    try:
        release_own_token(layout, token_id)
    except OSError as exc:
        log(f"cannot remove wake token {token_id}: {exc!r}")


def run_writer(
    config: AppConfig, request: RunRequest, *, spawner: Spawner, clock: Clock = SYSTEM_CLOCK,
) -> CoordinatorResult:
    layout = StateLayout.for_config(config)

    def log(message: str) -> None:
        log_event(layout, clock, message)

    if request.kind == "manual_reconcile" and request.sources is not None:
        refused = _refuse_unknown_sources(config, request.sources)
        if refused is not None:
            return refused
    try:
        layout.ensure_dirs()
        if request.kind in ("manual_reconcile", "manual_rebuild"):
            _create_manual_request(layout, request, clock)
    except OSError as exc:
        log(f"cannot prepare {layout.root}: {exc!r}")
        return _io_failure(str(exc))

    lock = WriterLock(layout.writer_lock, wait_seconds=request.wait_seconds)
    try:
        lease = lock.__enter__()
    except WriterLockBusy:
        if request.token_id is not None:
            _release_token(layout, request.token_id, log)
        status = read_status_lenient(layout) or StatusFile.initial()
        launch = wake_if_due(config, layout, spawner, clock=clock, log=log)
        return CoordinatorResult(
            "deferred", "lock_busy", None, None, _earliest_retry(status, clock.now()), launch, None, False,
            "writer lock busy",
        )
    except OSError as exc:
        log(f"cannot open the writer lock: {exc!r}")
        return _io_failure(str(exc))
    try:
        locked = _run_locked(config, layout, lease, request, clock, log)
    finally:
        lock.__exit__(None, None, None)

    if not locked.recheck:
        return locked.result
    return replace(locked.result, launch=wake_if_due(config, layout, spawner, clock=clock, log=log))


def _run_locked(
    config: AppConfig, layout: StateLayout, lease: WriterLease, request: RunRequest, clock: Clock, log: Log,
) -> _Locked:
    run_id = new_run_id(clock)
    kind = request.kind
    if request.token_id is not None:
        _release_token(layout, request.token_id, log)
    try:
        # The status comes first: when it cannot be read, putting leftovers back into pending
        # would already be a change made on top of state we do not understand.
        status = _load_status(layout)
    except (StatusUnreadableError, OSError) as exc:
        log(f"cannot read the state directory, nothing was run: {exc!r}")
        return _Locked(_io_failure(str(exc)), recheck=False)
    if isinstance(status, StatusCorruptError):
        # Read, but not parseable: repair it before anything else, so that the damage is gone
        # whatever the rest of this run does, and without charging either track.
        log(f"status.json is corrupt, attempting to rebuild it from the initial state: {status}")
        status = StatusFile.rebuilt(clock.now())
        try:
            write_status(layout, status)
        except Exception as exc:
            log(f"cannot write the repaired status, nothing was run: {exc!r}")
            return _Locked(_initial_write_failure(str(exc)), recheck=False)
        log(
            "status.json was rebuilt from the initial state; its previous backoff information could "
            f"not be kept; status_generation restarts at {status.status_generation}"
        )
    try:
        recovery = recover_orphans(layout, current_run_id=run_id)
        db_state = classify_db(config.local.db_path)
        summary = pending_summary(layout)
    except OSError as exc:
        log(f"cannot read the state directory, nothing was run: {exc!r}")
        return _Locked(_io_failure(str(exc)), recheck=False)
    now = clock.now()

    if kind == "manual_index" and db_state != "ok":
        return _branch_a(config, layout, db_state, clock, log)
    if is_fatal(db_state):
        return _branch_b(config, layout, request, status, db_state, summary, clock, log)
    return _branch_c(config, layout, lease, request, run_id, recovery.unknown, status, db_state, summary, now, clock, log)


def _load_status(layout: StateLayout) -> StatusFile | StatusCorruptError:
    """The error means "read, but could not be parsed": the caller repairs it. A file that was never
    written is the initial state. A read error (StatusUnreadableError) propagates: replacing a
    status we merely failed to read would erase every backoff."""
    try:
        status = read_status(layout)
    except StatusUnreadableError:
        raise
    except StatusCorruptError as exc:
        return exc
    return status if status is not None else StatusFile.initial()


def _branch_a(config: AppConfig, layout: StateLayout, db_state: DbState, clock: Clock, log: Log) -> _Locked:
    """C20: manual index on an index that is not ok. It runs no full sync and writes no status of its own;
    `_run_locked` may already have repaired a corrupt status.json before this is called (spec 6.7)."""
    reason = unavailable_reason(db_state)
    try:
        ensure_full_sync_request(layout, db_state, clock)
    except OSError as exc:
        log(f"cannot record the request for a {db_state} index: {exc!r}")
        return _Locked(_io_failure(str(exc)), recheck=False)
    outcome, outcome_reason = combine("manual_index", _NOT_NEEDED, Stage("skipped_unavailable", reason=reason))
    result = CoordinatorResult(
        outcome, outcome_reason, None, None, None, None, None, False, _fatal_message(config, db_state),
    )
    return _Locked(result, recheck=True)


def _fatal_outcome(kind: RunKind, full: Stage, marker: Stage, reason: ReasonCode) -> tuple[RunOutcome, CoordinatorReason | None]:
    """C16 R4: a manual reconcile / rebuild that cannot touch a fatal index did not do what it
    was asked and needs a human, so it is `failed` (exit 1) whether or not the attempt was
    charged. A worker and a manual index keep the table's `deferred`."""
    if kind in ("manual_reconcile", "manual_rebuild"):
        return "failed", reason
    return combine(kind, full, marker)


def _branch_b(
    config: AppConfig, layout: StateLayout, request: RunRequest, status: StatusFile, db_state: DbState,
    summary: PendingSummary, clock: Clock, log: Log,
) -> _Locked:
    """C22: the DB is fatal. Nothing is claimed or run. A pending full-sync REQUEST that is
    past its backoff is charged once against full_sync; other pending work (a damaged marker,
    a processing file nobody can name) is not a request and is not charged, but it is still
    work that cannot be done, so its stage is skipped_unavailable rather than not_needed."""
    reason = unavailable_reason(db_state)
    message = _fatal_message(config, db_state)
    now = clock.now()
    marker = Stage("skipped_unavailable", reason=reason) if summary.incremental_work > 0 else _NOT_NEEDED
    final = status
    if summary.full_sync_work == 0:
        full = _NOT_NEEDED
    elif summary.requests == 0:
        full = Stage("skipped_unavailable", reason=reason)
    elif not (request.ignore_backoff or is_due(status.full_sync, now)):
        full = _SKIPPED_BACKOFF
    else:
        full = Stage("skipped_unavailable", reason=reason)
        writer = _StatusWriter(layout)
        running = replace(
            status, run_id=new_run_id(clock), state="running", operation="unavailable", started_at=now,
            heartbeat_at=now, status_generation=status.status_generation + 1,
        )
        try:
            writer.write(running)
        except Exception as exc:
            log(f"cannot write the initial status: {exc!r}")
            return _Locked(_initial_write_failure(str(exc)), recheck=False)
        charged = record_track_outcome(
            status.full_sync, "full_sync", TrackOutcome("failed", reason, message, (), True), now=clock.now(),
        )
        final = replace(
            running, state="idle", heartbeat_at=None, full_sync=charged, status_generation=running.status_generation + 1,
        )
        try:
            writer.write(final)
        except Exception as exc:
            log(f"cannot write the final status: {exc!r}")
            outcome, outcome_reason = _fatal_outcome(request.kind, full, marker, reason)
            return _Locked(
                CoordinatorResult(outcome, outcome_reason, None, None, None, None, "final", False, message), recheck=False,
            )
    outcome, outcome_reason = _fatal_outcome(request.kind, full, marker, reason)
    result = CoordinatorResult(
        outcome, outcome_reason, None, None, _earliest_retry(final, clock.now()), None, None, False, message,
    )
    return _Locked(result, recheck=False)


def _run_full_sync(
    config: AppConfig, lease: WriterLease, merged: MergedRequest, db_state: DbState, requested: tuple[str, ...],
) -> RunResult:
    """`requested` are the ids of the stored source-scoped requests being satisfied. A full-scope
    run (rebuild, or a reconcile of everything) covers them whatever they say, and reports the
    ones the plan no longer has; a source-scoped run skips them itself."""
    extra = {"requested_sources": requested} if requested else {}
    if db_state == "missing" or merged.operation == "rebuild":
        return rebuild_locked(config, lease, **extra)
    if merged.scope == "sources":
        return reconcile_locked(config, lease, sources=merged.sources, skip_unknown_sources=True)
    return reconcile_locked(config, lease, **extra)


def _internal_error(exc: Exception, stage: str, log: Log) -> RunResult:
    """A sync core is meant to return a RunResult for everything it expects; an exception that
    still gets out (a bug, an unusable db_path, ...) is recorded as a failed stage with the
    runtime-only reason internal_error, so it is charged and backs off like any other failure
    and the traceback reaches the worker log."""
    log(f"the {stage} stage raised, it is recorded as failed: " + " | ".join(traceback.format_exc().strip().splitlines()))
    # A message that cannot be encoded would make the final status write fail and leave `running` behind.
    message = f"{type(exc).__name__}: {exc}".encode("utf-8", errors="replace").decode("utf-8")
    return RunResult("failed", "internal_error", 0, 0, 0, (), False, None, message)


def _branch_c(
    config: AppConfig, layout: StateLayout, lease: WriterLease, request: RunRequest, run_id: str,
    unknown: tuple[UnknownProcessing, ...], status: StatusFile, db_state: DbState, summary: PendingSummary,
    now: datetime, clock: Clock, log: Log,
) -> _Locked:
    kind = request.kind
    eligible, args = eligibility(
        kind, db_state, status, summary, sources=request.sources, ignore_backoff=request.ignore_backoff, now=now,
    )
    try:
        claimed = claim(
            layout, run_id, claim_requests=args.claim_requests, full_scope=args.full_scope, sources=args.sources,
            allow_rebuild=args.allow_rebuild, claim_markers=args.claim_markers, unknown=unknown,
        )
    except OSError as exc:
        log(f"claiming pending work failed, leftovers stay in processing/: {exc!r}")
        return _Locked(_io_failure(str(exc)), recheck=False)

    synthesized = None
    if eligible.full_sync and db_state != "ok":
        synthesized = synthesize_full_sync("no_index" if db_state == "missing" else "schema_older")
    # A damaged marker is owed a full-scope reconcile; a run limited to some sources cannot
    # pay it, so it is claimed (and put back by decide()) but never folded into the work.
    mergeable = claimed if args.full_scope else replace(
        claimed, markers=tuple(item for item in claimed.markers if item.marker is not None),
    )
    merged = merge_claimed(mergeable, full_sync_eligible=eligible.full_sync, synthesized=synthesized)
    parsable = [item for item in claimed.markers if item.marker is not None]
    plans_markers = eligible.incremental and bool(parsable)

    full_work = kind != "manual_index" and (
        summary.full_sync_work > 0 or (db_state != "ok" and summary.incremental_work > 0)
    )
    marker_work = summary.incremental_work > 0
    sources_blocked = kind == "manual_reconcile" and request.sources is not None and db_state != "ok"

    if merged is None and not plans_markers:
        full = _stage_without_run(eligible.full_sync, full_work, sources_blocked, db_state)
        marker = _marker_stage_without_run(eligible, marker_work, db_state, full)
        dispositions = decide(claimed, full_sync=None, completed_marker_keys=frozenset())
        return _finish_unrun(layout, kind, status, full, marker, dispositions, clock, log)

    operation = "+".join([*([merged.operation] if merged is not None else []), *(["index"] if plans_markers else [])])
    writer = _StatusWriter(layout)
    running = replace(
        status, run_id=run_id, state="running", operation=operation, started_at=now, heartbeat_at=now,
        status_generation=status.status_generation + 1,
    )
    try:
        writer.write(running)
    except Exception as exc:
        log(f"cannot write the initial status, nothing was run: {exc!r}")
        return _Locked(_initial_write_failure(str(exc)), recheck=False)

    heartbeat = _Heartbeat(writer, running, clock, log)
    heartbeat.start()
    full_result: RunResult | None = None
    marker_result: RunResult | None = None
    verdict: FullSyncVerdict | None = None
    completed_keys: frozenset[str] = frozenset()
    full_track, incremental_track = status.full_sync, status.incremental
    try:
        if merged is not None:
            requested = tuple(sorted({
                source for item in claimed.requests if item.request.scope == "sources" for source in item.request.sources
            }))
            try:
                full_result = _run_full_sync(config, lease, merged, db_state, requested)
            except Exception as exc:
                full_result = _internal_error(exc, "full sync", log)
            core_finished = full_result.outcome in _FINISHED
            if full_result.skipped_sources:
                # A stored request can outlive its sources. The ids are dropped for good (the
                # request is deleted below like any finished one), never retried.
                log(f"dropping source id(s) that are not in the current plan: {list(full_result.skipped_sources)}")
                if kind == "manual_reconcile" and request.sources is not None:
                    # The command asked for them by name, so it did not do what was asked.
                    full_result = replace(
                        full_result, outcome="failed", reason_code="config_error",
                        message=f"unknown source_root_id(s) requested: {list(full_result.skipped_sources)}",
                    )
            full_track = record_track_outcome(
                full_track, "full_sync", to_track_outcome(full_result, merged=merged), now=clock.now(),
            )
            verdict = FullSyncVerdict(merged.operation, merged.scope == "all", core_finished)
        full_finished = full_result is not None and full_result.outcome in _FINISHED
        if plans_markers and (db_state == "ok" or full_finished):
            try:
                marker_run = index_marker_paths_locked(config, lease, [item.marker.path for item in parsable])
            except Exception as exc:
                marker_result, completed_paths = _internal_error(exc, "marker", log), frozenset()
            else:
                marker_result, completed_paths = marker_run.result, marker_run.completed_paths
            incremental_track = record_track_outcome(
                incremental_track, "incremental", to_track_outcome(marker_result, merged=None), now=clock.now(),
            )
            completed_keys = frozenset(item.key for item in parsable if item.marker.path in completed_paths)
        dispositions = decide(claimed, full_sync=verdict, completed_marker_keys=completed_keys)
    finally:
        heartbeat.stop()

    if full_result is not None and full_result.outcome in _FINISHED:
        # Expired hook session markers go with a finished full sync (Plan 4 Task 2); a failure
        # here is only logged and must not change the outcome or any track.
        try:
            prune_sessions(layout, now=clock.now())
        except Exception as exc:
            log(f"pruning session markers failed: {exc!r}")
        try:
            prune_shadow_logs(layout, now=clock.now())
        except Exception as exc:
            log(f"pruning shadow logs failed: {exc!r}")

    final = replace(
        running, state="idle", heartbeat_at=None, full_sync=full_track, incremental=incremental_track,
        status_generation=running.status_generation + 1,
    )
    status_write_failed: Literal["final"] | None = None
    disposition_failed = False
    try:
        writer.write(final)
    except Exception as exc:
        status_write_failed = "final"
        log(f"cannot write the final status, claimed files stay in processing/: {exc!r}")
    else:
        try:
            apply_dispositions(layout, dispositions)
        except (OSError, ValueError) as exc:
            disposition_failed = True
            log(f"applying dispositions failed, the rest stays in processing/: {exc!r}")

    full = Stage("ran", full_result) if full_result is not None else _stage_without_run(
        eligible.full_sync, full_work, sources_blocked, db_state,
    )
    full_finished = full_result is not None and full_result.outcome in _FINISHED
    if marker_result is not None:
        marker = Stage("ran", marker_result)
    else:
        marker = _marker_stage_without_run(eligible, marker_work, db_state, full, full_ran_ok=full_finished)
    outcome, reason = combine(kind, full, marker)
    result = CoordinatorResult(
        outcome, reason, full_result, marker_result, _earliest_retry(final, clock.now()), None, status_write_failed,
        disposition_failed, _pick_message(full, marker),
    )
    return _Locked(result, recheck=status_write_failed is None and not disposition_failed)


def _stage_without_run(full_eligible: bool, full_work: bool, sources_blocked: bool, db_state: DbState) -> Stage:
    if sources_blocked:
        return Stage("skipped_unavailable", reason=unavailable_reason(db_state))
    if not full_eligible:
        return _SKIPPED_BACKOFF if full_work else _NOT_NEEDED
    return _NOT_NEEDED


def _marker_stage_without_run(
    eligible: Eligibility, marker_work: bool, db_state: DbState, full: Stage, *, full_ran_ok: bool = False,
) -> Stage:
    if not marker_work:
        return _NOT_NEEDED
    if db_state != "ok" and not full_ran_ok:
        return full if full.state in ("skipped_backoff", "skipped_unavailable") else _NOT_NEEDED
    if not eligible.incremental:
        return _SKIPPED_BACKOFF
    return _NOT_NEEDED


def _finish_unrun(
    layout: StateLayout, kind: RunKind, status: StatusFile, full: Stage, marker: Stage,
    dispositions: Mapping[Path, Disposition], clock: Clock, log: Log,
) -> _Locked:
    """Nothing runs: no status write is needed, so whatever was claimed (all of it restored by
    decide()) goes back immediately."""
    disposition_failed = False
    try:
        apply_dispositions(layout, dispositions)
    except (OSError, ValueError) as exc:
        disposition_failed = True
        log(f"applying dispositions failed, the rest stays in processing/: {exc!r}")
    outcome, reason = combine(kind, full, marker)
    result = CoordinatorResult(
        outcome, reason, None, None, _earliest_retry(status, clock.now()), None, None, disposition_failed, None,
    )
    return _Locked(result, recheck=not disposition_failed)
