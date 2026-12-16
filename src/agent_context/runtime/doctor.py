"""doctor: the read-only health report (spec 6.1, 6.7, 6.10, 3.3).

It reads the same files a reader may read and nothing else: it never takes the writer lock or
the wake guard, never creates a directory or a state file, never writes a log line, and opens
the database only through schema.open_reader (C19). The one thing it does that no other reader
does is discovery (spec 3.3: only reconcile and doctor run it); that is slow on real sources and
is not cached.

Odd state is reported, not raised: an unreadable state directory, a damaged status.json, wake
token or request, a missing, foreign or newer database. The two exceptions are the C14 exit
codes: a configuration error never gets this far (the CLI turns it into exit 2), and an identity
invariant violation found by discovery is part of the report and makes the exit code 3.
"""
from __future__ import annotations

import errno
import json
import os
import re
import sqlite3
import stat
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from agent_context.adapters.discovery import RepoRecord
from agent_context.ownership.identity import RepoIdentityCollisionError
from agent_context.pipeline import DuplicateSourceRootIdError, PlannedRun, plan_run
from agent_context.runtime.observe import DbState, Observation, classify_db, observe
from agent_context.runtime.pending import PendingSummary, pending_summary
from agent_context.runtime.statefiles import Clock, StateLayout, format_utc, parse_utc
from agent_context.runtime.status import (
    HEARTBEAT_STALE_SECONDS,
    StatusCorruptError,
    StatusFile,
    StatusUnreadableError,
    TrackState,
    is_due,
    read_status,
)
from agent_context.runtime.wake import WakeToken, _is_live, read_token
from agent_context.runtime.worklog import LOG_NAME
from agent_context.store import schema

if TYPE_CHECKING:
    from agent_context.config.models import AppConfig

StatusFileState = Literal["ok", "absent", "corrupt", "unreadable"]
WakeState = Literal["none", "worker", "cooldown", "worker_expired", "cooldown_expired", "unusable"]
LogCategory = Literal["spawn", "cooldown", "repair"]
Baseline = Literal["present", "none", "unavailable"]

# observe() lets an OSError from the pending census escape; a doctor that cannot read the state
# directory has nothing better to say than this, and it is not a row of the spec 6.7 table.
STATE_UNREADABLE = "state_unreadable"

# Only the tail of the capped log is read, so a log at its cap costs a bounded read.
LOG_TAIL_BYTES = 256 * 1024
LOG_EVENT_LIMIT = 10
_LOG_LINE_LIMIT = 300

# worklog.open_capped_log refuses a worker.log that is not a regular file, so spawn_detached fails
# and every hook retries without a log to show for it. Manual reconcile and rebuild never spawn.
WORKER_LOG_NOT_REGULAR = "worker.log is not a regular file; automatic detached workers cannot start"

# try_launch installs the token with os.replace, which cannot put a file over a directory: it raises
# inside the guard, the spawner is never reached, and every hook fails the same way. A FIFO, a device
# and a symlink (even to a directory) at that path are simply replaced.
WAKE_TOKEN_IS_DIRECTORY = (
    "wake.token is a directory; launchers cannot install a token, so automatic detached workers cannot start"
)

COOLDOWN_ADVICE = (
    "No worker is handling the pending work right now: the wake cooldown is holding launchers back "
    "because the state directory could not record the last run. Check the permissions, the filesystem "
    "and the I/O health of {state_dir}, then retry after the cooldown expires."
)

# rebuild refuses a run that is not clean (discovery or ownership incomplete, or a planned source that fails to
# enumerate), and a first build or an upgrade of an older index is a rebuild. The first text is for a plan doctor
# can already see is unclean; the second for a past refusal it can no longer see the cause of.
PLAN_INCOMPLETE_ADVICE = (
    "The index cannot be built or upgraded while the current source plan is incomplete. Fix the repository, "
    "scan-root, ownership, or configured-source problem; use `agent-context inventory` when the discovery section "
    "does not identify it, then run `agent-context rebuild`."
)
# The same condition for a database that must be removed by hand first: PLAN_INCOMPLETE_ADVICE ends in "run rebuild",
# which would fail on the database that is still there, so this one sends the operator back to doctor instead.
PLAN_INCOMPLETE_FATAL_ADVICE = (
    "The index cannot be replaced while the current source plan is incomplete. Fix the repository, scan-root, "
    "ownership, or configured-source problem (use `agent-context inventory` when the discovery section does not "
    "identify it), then run `agent-context doctor` again for the instructions for the index."
)
LAST_REBUILD_REFUSED_ADVICE = (
    "The last rebuild was refused because discovery or ownership was incomplete, or a source failed to enumerate. "
    "Fix that problem, then run `agent-context rebuild`."
)
# Every writer, a rebuild included, reads status.json first and ends with state_io_failed when it cannot.
STATUS_UNREADABLE_FIRST_ADVICE = (
    "status.json cannot be read because of an I/O or permission error, or because it is not a regular file, so no "
    "writer can run, including a rebuild. Fix status.json first: check the permissions and the filesystem of "
    "{state_dir}, and that the path is a regular file. The advice for the index follows once status.json can be read."
)
RECONCILE_BACKOFF_ADVICE = (
    "Full sync is still in backoff; use `agent-context reconcile --ignore-backoff` to run before next_retry_after."
)
INDEX_AFTER_STATE_DIRECTORY = "db_state is {db_state}: the advice for the index follows once the state directory can be read."
CHANGES_BLOCKED = "Discovery found changes (listed above); they can be applied once the problem above is fixed."
REBUILD_BACKOFF_ADVICE = (
    "Full sync is still in backoff; use `agent-context rebuild --ignore-backoff` to retry before next_retry_after."
)


@dataclass(frozen=True)
class StatusReport:
    file: StatusFileState
    state: str | None
    operation: str | None
    run_id: str | None
    heartbeat_age_seconds: float | None


@dataclass(frozen=True)
class TrackReport:
    last_result: str | None
    consecutive_failures: int
    next_retry_after: datetime | None
    reason: str | None
    message: str | None
    failed_sources: tuple[str, ...]


@dataclass(frozen=True)
class PendingReport:
    full_sync_work: int
    incremental_work: int
    corrupt: int
    processing: int
    requests: int
    oldest_created_at: datetime | None


@dataclass(frozen=True)
class WakeReport:
    state: WakeState
    created_at: datetime | None
    owner_pid: int | None
    age_seconds: float | None
    stale_seconds: int
    remaining_seconds: float | None


@dataclass(frozen=True)
class LogEvent:
    category: LogCategory
    line: str


@dataclass(frozen=True)
class RootEnumeration:
    source_root_id: str
    kind: str | None
    last_enum_status: str | None
    last_enum_at: datetime | None
    age_seconds: float | None


@dataclass(frozen=True)
class RepoEntry:
    repo_identity: str
    common_dir: str
    scan_root_id: str
    main_checkout_relative: str | None
    status: str
    previous_scan_root_id: str | None = None
    previous_main_checkout_relative: str | None = None


@dataclass(frozen=True)
class DiscoveryReport:
    baseline: Baseline
    complete: bool | None
    observed_repos: int
    new: tuple[RepoEntry, ...]
    vanished: tuple[RepoEntry, ...]
    ownership_changed: tuple[RepoEntry, ...]
    ambiguous: tuple[RepoEntry, ...]
    scan_root_errors: tuple[tuple[str, str], ...]
    git_errors: tuple[RepoEntry, ...]
    identity_error: str | None
    error: str | None


@dataclass(frozen=True)
class IngestErrorEntry:
    source_root_id: str
    relative_path: str
    error_kind: str
    message: str


@dataclass(frozen=True)
class IngestErrorsReport:
    count: int
    by_kind: dict[str, int]
    items: tuple[IngestErrorEntry, ...]


EMPTY_INGEST_ERRORS = IngestErrorsReport(count=0, by_kind={}, items=())


@dataclass(frozen=True)
class DoctorReport:
    generated_at: datetime
    state: str
    reason: str | None
    status_generation: int | None
    state_dir: str
    db_path: str
    db_state: DbState
    index_error: str | None
    status: StatusReport
    full_sync: TrackReport | None
    incremental: TrackReport | None
    pending: PendingReport | None
    pending_error: str | None
    wake: WakeReport
    wake_token_error: str | None
    log_events: tuple[LogEvent, ...]
    worker_log_error: str | None
    source_roots: tuple[RootEnumeration, ...]
    discovery: DiscoveryReport
    suggestions: tuple[str, ...]
    ingest_errors: IngestErrorsReport = EMPTY_INGEST_ERRORS


@dataclass(frozen=True)
class _PlanFacts:
    """unclean: a rebuild is currently known to fail (the plan failed, discovery or ownership is incomplete, or a
    planned source already carries an enumeration error; an ambiguous repo that no source uses does not count).
    ambiguous_used: some planned source uses an ambiguous repo, so that source fails to enumerate."""

    unclean: bool
    ambiguous_used: bool


@dataclass(frozen=True)
class _Index:
    roots: tuple[RootEnumeration, ...]
    manifest: dict[str, RepoEntry]
    has_baseline: bool
    ingest_errors: IngestErrorsReport


def exit_code(report: DoctorReport) -> int:
    """C14. A configuration error (2) is raised before a report exists."""
    if report.discovery.identity_error is not None:
        return 3
    return 1 if report.state in ("failed", "unavailable") else 0


def collect(config: AppConfig, *, clock: Clock) -> DoctorReport:
    layout = StateLayout.for_config(config)
    now = clock.now()
    db_path = config.local.db_path

    try:
        observation = observe(config, layout, clock=clock)
    except OSError as exc:
        observation = Observation("failed", STATE_UNREADABLE, None)
        unreadable_detail: str | None = str(exc)
    else:
        unreadable_detail = None

    status_state, status = _read_status(layout)
    db_state = classify_db(db_path)
    index, index_error = _read_index(db_path, now) if db_state == "ok" else (None, None)
    pending, pending_error = _read_pending(layout)
    wake = _wake_report(layout, config.local.wake.stale_seconds, now)
    discovery, planned_ids, plan = _discover(config, index, now)
    roots = _source_roots(index, planned_ids, now)

    # A state directory that cannot be listed is the observed state whatever observe() saw first (spec 6.1): every
    # writer command fails on it, so no suggestion may send the operator to the database or to a reconcile.
    pending_error = pending_error or unreadable_detail
    state, reason = (observation.state, observation.reason) if pending_error is None else ("failed", STATE_UNREADABLE)

    report = DoctorReport(
        generated_at=now,
        state=state,
        reason=reason,
        status_generation=observation.status_generation,
        state_dir=str(layout.root),
        db_path=str(db_path),
        db_state=db_state,
        index_error=index_error,
        status=_status_report(status_state, status, now),
        full_sync=_track_report(status.full_sync) if status is not None else None,
        incremental=_track_report(status.incremental) if status is not None else None,
        pending=pending,
        pending_error=pending_error,
        wake=wake,
        wake_token_error=_wake_token_error(layout),
        log_events=_log_events(layout),
        worker_log_error=_worker_log_error(layout),
        source_roots=roots,
        discovery=discovery,
        suggestions=(),
        ingest_errors=index.ingest_errors if index is not None else EMPTY_INGEST_ERRORS,
    )
    return replace(report, suggestions=tuple(_suggestions(report, plan=plan)))


# --- status.json, pending work, wake token --------------------------------------------------------

def _read_status(layout: StateLayout) -> tuple[StatusFileState, StatusFile | None]:
    """An absent status.json is the initial state, which is what a writer would start from."""
    try:
        status = read_status(layout)
    except StatusUnreadableError:
        return "unreadable", None
    except StatusCorruptError:
        return "corrupt", None
    if status is None:
        return "absent", StatusFile.initial()
    return "ok", status


def _status_report(state: StatusFileState, status: StatusFile | None, now: datetime) -> StatusReport:
    if state != "ok" or status is None:
        return StatusReport(state, None, None, None, None)
    heartbeat_age = (now - status.heartbeat_at).total_seconds() if status.heartbeat_at is not None else None
    return StatusReport("ok", status.state, status.operation, status.run_id, _rounded(heartbeat_age))


def _track_report(track: TrackState) -> TrackReport:
    return TrackReport(
        track.last_result, track.consecutive_failures, track.next_retry_after, track.last_reason_code,
        track.last_message, track.failed_sources,
    )


def _read_pending(layout: StateLayout) -> tuple[PendingReport | None, str | None]:
    try:
        summary: PendingSummary = pending_summary(layout)
    except OSError as exc:
        return None, str(exc)
    return PendingReport(
        summary.full_sync_work, summary.incremental_work, summary.corrupt, summary.processing, summary.requests,
        summary.oldest_created_at,
    ), None


def _wake_report(layout: StateLayout, stale_seconds: int, now: datetime) -> WakeReport:
    """The token as an unlocked reader sees it. A live worker token means a worker is
    responsible; a live cooldown token means nobody is."""
    try:
        os.stat(layout.wake_token)
    except (FileNotFoundError, NotADirectoryError):
        return WakeReport("none", None, None, None, stale_seconds, None)
    except OSError:
        return WakeReport("unusable", None, None, None, stale_seconds, None)
    token: WakeToken | None = read_token(layout)
    if token is None:
        return WakeReport("unusable", None, None, None, stale_seconds, None)
    age = (now - token.created_at).total_seconds()
    if _is_live(token, now, stale_seconds):
        state: WakeState = "cooldown" if token.cooldown else "worker"
        remaining: float | None = max(0.0, stale_seconds - abs(age))
    else:
        state = "cooldown_expired" if token.cooldown else "worker_expired"
        remaining = 0.0
    return WakeReport(state, token.created_at, token.owner_pid, _rounded(age), stale_seconds, _rounded(remaining))


def _wake_token_error(layout: StateLayout) -> str | None:
    """WAKE_TOKEN_IS_DIRECTORY when wake.token itself is a directory. lstat, so a symlink to a
    directory (which os.replace replaces) is not one; a path that cannot be examined is None."""
    try:
        mode = os.lstat(layout.wake_token).st_mode
    except OSError:
        return None
    return WAKE_TOKEN_IS_DIRECTORY if stat.S_ISDIR(mode) else None


# --- worker.log -----------------------------------------------------------------------------------

def _log_category(line: str) -> LogCategory | None:
    if "status.json is corrupt" in line or "status.json was rebuilt" in line or "repaired status" in line:
        return "repair"
    if "cooldown" in line:
        return "cooldown"
    if "worker start took" in line or "spawning the worker" in line:
        return "spawn"
    return None


def _read_log_tail(path: Path) -> tuple[bytes, bool]:
    """(the last LOG_TAIL_BYTES of the log, whether that window starts in the middle of a line).
    The file is opened non-blocking and the same descriptor is checked to be a regular file, so a
    FIFO or a device at this path is simply no log."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        size = handle.seek(0, os.SEEK_END)
        start = max(0, size - LOG_TAIL_BYTES)
        if start == 0:
            handle.seek(0)
            return handle.read(LOG_TAIL_BYTES), False
        # One byte before the window tells whether the window begins on a line start.
        handle.seek(start - 1)
        raw = handle.read(LOG_TAIL_BYTES + 1)
        return raw[1:], raw[:1] != b"\n"


def _log_events(layout: StateLayout) -> tuple[LogEvent, ...]:
    """The newest spawn-timeout, cooldown and repair lines of the capped worker log. A bounded
    read of its tail; a log that is missing, unreadable, not a regular file or not text is simply
    no lines."""
    try:
        raw, cut = _read_log_tail(layout.logs_dir / LOG_NAME)
    except OSError:
        return ()
    lines = raw.decode("utf-8", errors="replace").splitlines()
    if cut:
        lines = lines[1:]
    events = [
        LogEvent(category, line[:_LOG_LINE_LIMIT]) for line in lines if (category := _log_category(line)) is not None
    ]
    return tuple(events[-LOG_EVENT_LIMIT:])


def _worker_log_error(layout: StateLayout) -> str | None:
    """WORKER_LOG_NOT_REGULAR when logs/worker.log exists but, symlinks followed (as
    open_capped_log follows them), is not a regular file: a FIFO, a device, a directory, a
    symlink to /dev/null. Anything else is None: a regular file, a missing or dangling path (the
    log would be created), and a path that cannot even be examined (EACCES, ELOOP, EIO), where
    nothing can be said about the log."""
    try:
        mode = os.stat(layout.logs_dir / LOG_NAME).st_mode
    except OSError:
        return None
    return None if stat.S_ISREG(mode) else WORKER_LOG_NOT_REGULAR


# --- the index: manifest and per-root enumeration times -------------------------------------------

def _read_index(db_path: Path, now: datetime) -> tuple[_Index | None, str | None]:
    try:
        conn = schema.open_reader(db_path)
    except (schema.SchemaMismatchError, schema.JournalModeError, sqlite3.Error, OSError) as exc:
        return None, str(exc)
    try:
        conn.execute("BEGIN")
        meta = schema.read_meta(conn)
        root_rows = conn.execute(
            "SELECT source_root_id, kind, last_enum_status, last_enum_at FROM source_roots ORDER BY source_root_id"
        ).fetchall()
        repo_rows = conn.execute(
            "SELECT repo_identity, common_dir, scan_root_id, main_checkout_relative, status FROM repos "
            "ORDER BY repo_identity"
        ).fetchall()
        ingest_rows = conn.execute(
            "SELECT source_root_id, relative_path, error_kind, message FROM ingest_errors "
            "ORDER BY source_root_id, relative_path"
        ).fetchall()
        # A hand-edited index can hold a BLOB where the schema says text. It is caught while the rows
        # become report values, so it ends up in index_error and not later in a sort or a render.
        manifest = {entry.repo_identity: entry for entry in map(_repo_entry, repo_rows)}
        roots = tuple(_root(row, now) for row in root_rows)
        ingest_items = tuple(_ingest_error_entry(row) for row in ingest_rows)
        counts: dict[str, int] = {}
        for item in ingest_items:
            counts[item.error_kind] = counts.get(item.error_kind, 0) + 1
        ingest_errors = IngestErrorsReport(
            count=len(ingest_items),
            by_kind={kind: counts[kind] for kind in sorted(counts)},
            items=ingest_items,
        )
    except (sqlite3.Error, TypeError, KeyError) as exc:
        return None, str(exc)
    finally:
        try:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        finally:
            conn.close()
    # A clean full sync (rebuild included) writes the whole manifest, so an empty manifest after
    # one is a real "no repos" baseline; before the first one it is "nothing recorded yet".
    has_baseline = bool(manifest) or meta["last_clean_generation"] is not None
    return _Index(roots, manifest, has_baseline, ingest_errors), None


def _text(value: object, where: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{where} holds {type(value).__name__}, not text")
    return value


def _text_or_none(value: object, where: str) -> str | None:
    return None if value is None else _text(value, where)


def _repo_entry(row: Sequence[object]) -> RepoEntry:
    return RepoEntry(
        _text(row[0], "repos.repo_identity"), _text(row[1], "repos.common_dir"), _text(row[2], "repos.scan_root_id"),
        _text_or_none(row[3], "repos.main_checkout_relative"), _text(row[4], "repos.status"),
    )


def _ingest_error_entry(row: Sequence[object]) -> IngestErrorEntry:
    return IngestErrorEntry(
        _text(row[0], "ingest_errors.source_root_id"),
        _text(row[1], "ingest_errors.relative_path"),
        _text(row[2], "ingest_errors.error_kind"),
        _text(row[3], "ingest_errors.message"),
    )


def _root(row: Sequence[object], now: datetime) -> RootEnumeration:
    enumerated_at = _text_or_none(row[3], "source_roots.last_enum_at")
    return RootEnumeration(
        _text(row[0], "source_roots.source_root_id"), _text(row[1], "source_roots.kind"),
        _text_or_none(row[2], "source_roots.last_enum_status"), _parse_time(enumerated_at), _age(enumerated_at, now),
    )


def _parse_time(value: object) -> datetime | None:
    try:
        return parse_utc(value)
    except ValueError:
        return None


def _age(value: object, now: datetime) -> float | None:
    parsed = _parse_time(value)
    return None if parsed is None else _rounded((now - parsed).total_seconds())


def _source_roots(
    index: _Index | None, planned: dict[str, str], now: datetime,
) -> tuple[RootEnumeration, ...]:
    """Every source root the index knows, plus every one the current configuration would
    enumerate that the index has never seen (spec 6.10)."""
    known = {root.source_root_id: root for root in index.roots} if index is not None else {}
    missing = [
        RootEnumeration(source_root_id, kind, None, None, None)
        for source_root_id, kind in sorted(planned.items()) if source_root_id not in known
    ]
    return tuple(sorted([*known.values(), *missing], key=lambda root: root.source_root_id))


# --- discovery (spec 3.3) -------------------------------------------------------------------------

def _entry(repo: RepoRecord) -> RepoEntry:
    return RepoEntry(repo.repo_identity, str(repo.common_dir), repo.scan_root_id, repo.main_checkout_relative, repo.status)


def _discover(config: AppConfig, index: _Index | None, now: datetime) -> tuple[DiscoveryReport, dict[str, str], _PlanFacts]:
    """What reconcile would see right now, compared with the manifest the index recorded.
    Returns the report, {source_root_id: kind} of the planned sources, and facts about the plan that only feed
    the suggestions (they are not part of the report); see _PlanFacts."""
    baseline: Baseline = "unavailable" if index is None else ("present" if index.has_baseline else "none")
    try:
        run: PlannedRun = plan_run(config)
    except (DuplicateSourceRootIdError, RepoIdentityCollisionError) as exc:
        return _discovery_failure(baseline, identity_error=str(exc)), {}, _PlanFacts(unclean=True, ambiguous_used=False)
    except OSError as exc:
        return _discovery_failure(baseline, error=str(exc)), {}, _PlanFacts(unclean=True, ambiguous_used=False)

    # Git rejecting a repo gives it a synthetic git-error identity, so the repo it replaces looks gone
    # while nothing about it is known. plan_run already counts that as an incomplete discovery (spec 3.3),
    # the same definition reconcile and rebuild use; the rejected repo is neither new nor changed.
    git_errors = [_entry(repo) for repo in sorted(run.repos, key=lambda r: r.repo_identity) if repo.status == "git_error"]
    complete = run.discovery_complete
    current = {repo.repo_identity: _entry(repo) for repo in run.repos}
    manifest = index.manifest if index is not None else {}
    new: list[RepoEntry] = []
    changed: list[RepoEntry] = []
    vanished: list[RepoEntry] = []
    if baseline == "present":
        for identity, entry in sorted(current.items()):
            if entry.status == "git_error":
                continue
            previous = manifest.get(identity)
            if previous is None:
                new.append(entry)
            elif previous.status == "ok" and entry.status == "ok" and (
                previous.scan_root_id, previous.main_checkout_relative,
            ) != (entry.scan_root_id, entry.main_checkout_relative):
                changed.append(
                    RepoEntry(
                        entry.repo_identity, entry.common_dir, entry.scan_root_id, entry.main_checkout_relative,
                        entry.status, previous.scan_root_id, previous.main_checkout_relative,
                    )
                )
        # A repo that is merely not seen is only gone when every scan root could be read and Git accepted
        # every repo. A manifest row that recorded a rejected repo is not a repo, so it never vanishes.
        if complete:
            vanished = [
                entry for identity, entry in sorted(manifest.items())
                if identity not in current and entry.status != "git_error"
            ]
    ambiguous = [entry for _, entry in sorted(current.items()) if entry.status == "ambiguous"]
    report = DiscoveryReport(
        baseline=baseline, complete=complete, observed_repos=len(current), new=tuple(new), vanished=tuple(vanished),
        ownership_changed=tuple(changed), ambiguous=tuple(ambiguous),
        scan_root_errors=tuple(sorted(run.scan_root_errors.items())), git_errors=tuple(git_errors),
        identity_error=None, error=None,
    )
    facts = _PlanFacts(
        unclean=(
            not run.discovery_complete or not run.ownership_complete
            or any(plan.planned_error is not None for plan in run.sources)
        ),
        ambiguous_used=any(plan.repo is not None and plan.repo.status == "ambiguous" for plan in run.sources),
    )
    return report, {plan.source_root_id: plan.kind for plan in run.sources}, facts


def _discovery_failure(baseline: Baseline, *, identity_error: str | None = None, error: str | None = None) -> DiscoveryReport:
    return DiscoveryReport(baseline, None, 0, (), (), (), (), (), (), identity_error, error)


# --- suggestions ----------------------------------------------------------------------------------

_Outlook = Literal["workers_start", "cooldown", "cannot_start"]


def _outlook(report: DoctorReport) -> _Outlook:
    """Whether a hook can wake a worker for pending work. An error that stops every automatic launch outranks a
    live cooldown, which outranks the normal case; manual reconcile is unaffected by all of them."""
    if report.worker_log_error is not None or report.wake_token_error is not None:
        return "cannot_start"
    return "cooldown" if report.wake.state == "cooldown" else "workers_start"


def _requested_advice(outlook: _Outlook) -> str:
    if outlook == "cannot_start":
        return (
            "Automatic detached workers cannot start because of the problem reported above; run "
            "`agent-context reconcile` to process it now."
        )
    when = "After the wake cooldown expires, the next hook can wake a worker for it" if outlook == "cooldown" else (
        "The next hook wakes a worker for it"
    )
    return f"Pending work is waiting. {when}; run `agent-context reconcile` to process it now."


def _corrupt_status_advice(outlook: _Outlook) -> str:
    lost = "The backoff information it held cannot be recovered."
    if outlook == "cannot_start":
        return (
            "status.json cannot be parsed. Automatic detached workers cannot start because of the problem reported "
            f"above; run `agent-context reconcile` to repair it now. {lost}"
        )
    when = (
        "after the wake cooldown expires, the next hook can wake a repair worker"
        if outlook == "cooldown" else "the next hook wakes a repair worker automatically"
    )
    return f"status.json cannot be parsed. A writer repairs it: {when}, and `agent-context reconcile` repairs it now. {lost}"


def _in_backoff(track: TrackReport | None, now: datetime) -> bool:
    """The rule the coordinator applies to a full sync, including its treatment of a far-future deadline."""
    if track is None:
        return False
    return not is_due(replace(TrackState.initial(), next_retry_after=track.next_retry_after), now)


def _state_unreadable_advice(report: DoctorReport) -> str:
    return (
        f"The state directory cannot be read ({report.pending_error}). Check the permissions and the filesystem "
        f"of {report.state_dir}."
    )


def _writers_blocked(report: DoctorReport) -> str | None:
    """The first two preconditions of every suggestion that recommends a writer command (rebuild, reconcile, or
    removing the database by hand and rebuilding): the state directory can be listed, and status.json can be read.
    Every writer fails with state_io_failed on either, so the advice for the first one that fails replaces the
    command. A third precondition, a source plan that is not known to be incomplete, only applies to a rebuild
    (see _rebuild_blocked); the fourth, backoff, never replaces anything (see _backoff_note)."""
    if report.pending_error is not None:
        return _state_unreadable_advice(report)
    if report.status.file == "unreadable":
        return STATUS_UNREADABLE_FIRST_ADVICE.format(state_dir=report.state_dir)
    return None


def _backoff_note(report: DoctorReport, sentence: str) -> str:
    """Appended, never replacing: a manual rebuild or reconcile is deferred while full_sync is in backoff, by the rule
    the coordinator applies (is_due), unless it carries --ignore-backoff."""
    return f" {sentence}" if _in_backoff(report.full_sync, report.generated_at) else ""


def _rebuild_advice(report: DoctorReport, usual: str, *, plan: _PlanFacts) -> str:
    blocked = _writers_blocked(report)
    if blocked is not None:
        return blocked
    if plan.unclean:
        advice = PLAN_INCOMPLETE_ADVICE
    elif report.full_sync is not None and report.full_sync.reason == "incomplete_run":
        advice = LAST_REBUILD_REFUSED_ADVICE
    else:
        advice = usual
    return advice + _backoff_note(report, REBUILD_BACKOFF_ADVICE)


def _remove_then_rebuild_advice(report: DoctorReport, plan: _PlanFacts, *, head: str, open_tail: str) -> str:
    """For a database that is never touched automatically: the non-destructive way out comes first, and removing the
    file by hand is advised only when the rebuild that follows can work."""
    blocked = _writers_blocked(report)
    if blocked is not None:
        return f"{head}. {blocked}"
    if plan.unclean:
        return f"{head}. {PLAN_INCOMPLETE_FATAL_ADVICE}"
    return f"{head}{open_tail}{_backoff_note(report, REBUILD_BACKOFF_ADVICE)}"


def _failed_track_advice(outlook: _Outlook) -> str:
    start = (
        "Review the failed track and discovery details above, fix the problem, then run `agent-context reconcile "
        "--ignore-backoff` to retry now"
    )
    if outlook == "cannot_start":
        return (
            f"{start}; automatic detached workers cannot start because of the problem reported above, so no "
            "automatic retry will run."
        )
    return f"{start}; otherwise the retry waits for next_retry_after and the next hook."


def _suggestions(report: DoctorReport, *, plan: _PlanFacts) -> list[str]:
    state, reason = report.state, report.reason
    outlook = _outlook(report)
    out: list[str] = []
    if state == "unavailable":
        if reason == "no_index":
            out.append(
                _rebuild_advice(report, "There is no index yet: build it with `agent-context rebuild`.", plan=plan)
            )
        elif reason == "schema_newer":
            out.append(
                _remove_then_rebuild_advice(
                    report, plan,
                    head=f"{report.db_path} was written by a newer agent-context and is never downgraded: use the newer version",
                    open_tail=", or once you have confirmed the file can go, remove it by hand and run `agent-context rebuild`.",
                )
            )
        elif report.db_state == "older":
            out.append(
                _rebuild_advice(
                    report, "The index was written by an older schema: `agent-context rebuild` recreates it.",
                    plan=plan,
                )
            )
        else:
            out.append(
                _remove_then_rebuild_advice(
                    report, plan,
                    head=(
                        f"Cannot confirm that {report.db_path} is an index created by this tool (its schema version "
                        "cannot be read, or it is not in WAL journal mode). Nothing is deleted automatically"
                    ),
                    open_tail=": once you have confirmed the file can go, remove it by hand and run `agent-context rebuild`.",
                )
            )
    elif state == "failed":
        if reason in ("full_sync_failed", "incremental_failed"):
            out.append(_failed_track_advice(outlook))
        elif reason == "stale_worker":
            out.append(
                f"A writer stopped without finishing (no heartbeat for over {HEARTBEAT_STALE_SECONDS}s). The next "
                "writer recovers its leftover work and rewrites status.json; run `agent-context reconcile` to "
                "recover now." + _backoff_note(report, RECONCILE_BACKOFF_ADVICE)
            )
        elif reason == "status_corrupt" and report.status.file == "unreadable":
            out.append(
                "status.json cannot be read because of an I/O or permission error, or because it is not a regular "
                f"file, so no writer will overwrite it. Check the permissions and the filesystem of {report.state_dir}, "
                "and that the path is a regular file."
            )
        elif reason == "status_corrupt":
            out.append(_corrupt_status_advice(outlook))
        elif reason == STATE_UNREADABLE:
            out.append(_state_unreadable_advice(report))
            if report.db_state != "ok":
                out.append(INDEX_AFTER_STATE_DIRECTORY.format(db_state=report.db_state))
    elif state == "requested":
        if reason == "never_reconciled":
            out.append(
                "No reconcile has completed yet: run `agent-context reconcile`."
                + _backoff_note(report, RECONCILE_BACKOFF_ADVICE)
            )
        else:
            out.append(_requested_advice(outlook) + _backoff_note(report, RECONCILE_BACKOFF_ADVICE))
    elif state == "running":
        out.append(
            f"A writer is running; no action is needed. If its heartbeat stops for more than "
            f"{HEARTBEAT_STALE_SECONDS}s doctor reports stale_worker."
        )
    if report.wake.state == "cooldown":
        out.append(COOLDOWN_ADVICE.format(state_dir=report.state_dir))
    discovery = report.discovery
    if discovery.new or discovery.vanished or discovery.ownership_changed:
        blocked = _writers_blocked(report)
        out.append(
            CHANGES_BLOCKED if blocked is not None else
            "Discovery found changes: `agent-context reconcile` applies them."
            + _backoff_note(report, RECONCILE_BACKOFF_ADVICE)
        )
    if discovery.git_errors:
        out.append(
            "Git rejected a repo (see the git errors above): fix the repository. Any source indexed from it fails to "
            "enumerate, and nothing indexed for it is removed until Git accepts it again."
        )
    if discovery.ambiguous:
        unique = "Ambiguous repos have no unique main checkout (only worktrees were seen, or several main checkouts)"
        out.append(
            f"{unique}: reconcile keeps reporting the sources that use them as failed sources until that is resolved."
            if plan.ambiguous_used else
            f"{unique}; no configured source uses them, so nothing fails now, but a source that uses one will fail "
            "to enumerate until that is resolved."
        )
    return out


# --- rendering ------------------------------------------------------------------------------------

def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 3)


def _json_default(value: object) -> str:
    if isinstance(value, datetime):
        return format_utc(value)
    raise TypeError(f"cannot serialize {type(value).__name__}")


def to_dict(report: DoctorReport) -> dict[str, object]:
    """The report's fields as plain data, plus the exit code; datetimes are left for render_json."""
    data = asdict(report)
    data["ingest_errors"] = {
        "count": report.ingest_errors.count,
        "by_kind": dict(report.ingest_errors.by_kind),
        "items": [asdict(item) for item in report.ingest_errors.items],
    }
    data["exit_code"] = exit_code(report)
    return data


_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def _printable(text: str) -> str:
    """The output stream may be strict UTF-8, which cannot encode a lone surrogate (a hand-edited
    status.json can still carry one); every other character is kept."""
    return _LONE_SURROGATE.sub("\ufffd", text)


def render_json(report: DoctorReport) -> str:
    return _printable(json.dumps(to_dict(report), sort_keys=True, ensure_ascii=False, indent=2, default=_json_default))


def _span(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    if seconds < 0:
        return f"{-seconds:.0f}s in the future"
    if seconds < 120:
        return f"{seconds:.0f}s"
    if seconds < 7200:
        return f"{seconds / 60:.0f}min"
    if seconds < 172800:
        return f"{seconds / 3600:.1f}h"
    return f"{seconds / 86400:.1f}d"


def _since(seconds: float | None) -> str:
    """How long ago something happened; a timestamp ahead of the clock has no "ago"."""
    return _span(seconds) if seconds is not None and seconds < 0 else f"{_span(seconds)} ago"


def _track_lines(name: str, track: TrackReport | None, status_file: StatusFileState) -> list[str]:
    if track is None:
        return [f"{name}: unknown (status.json is {status_file})"]
    line = f"{name}: last_result={track.last_result or 'none'} consecutive_failures={track.consecutive_failures}"
    if track.next_retry_after is not None:
        line += f" next_retry_after={format_utc(track.next_retry_after)}"
    lines = [line]
    if track.reason is not None or track.message is not None:
        lines.append(f"  reason: {track.reason or '-'}" + (f" ({track.message})" if track.message else ""))
    if track.failed_sources:
        lines.append(f"  failed_sources: {', '.join(track.failed_sources)}")
    return lines


def _wake_lines(wake: WakeReport, *, launcher_cannot_replace: bool = False) -> list[str]:
    if wake.state == "none":
        return ["wake token: none (no worker is on its way)"]
    if wake.state == "unusable":
        if launcher_cannot_replace:
            return ["wake token: present but unusable (see below)"]
        return ["wake token: present but unusable (unreadable, incomplete or no UTC offset); the next launcher replaces it"]
    age, remaining = _span(wake.age_seconds), _span(wake.remaining_seconds)
    detail = f"pid={wake.owner_pid} age={age}"
    if wake.state == "worker":
        return [f"wake token: worker token, a worker is responsible for the pending work ({detail}, remaining {remaining} of {wake.stale_seconds}s)"]
    if wake.state == "cooldown":
        return [
            f"wake cooldown: NO worker is handling the work ({detail}, remaining {remaining} of {wake.stale_seconds}s)",
            "  the cooldown holds launchers back after a run whose outcome could not be recorded",
        ]
    kind = "cooldown" if wake.state == "cooldown_expired" else "worker token"
    return [f"wake token: expired {kind} ({detail}); the next trigger replaces it and starts a worker"]


def _entry_text(entry: RepoEntry) -> str:
    where = f"{entry.scan_root_id}:{entry.main_checkout_relative}" if entry.main_checkout_relative else entry.scan_root_id
    text = f"{entry.repo_identity} ({entry.common_dir}; {where})"
    if entry.previous_scan_root_id is not None or entry.previous_main_checkout_relative is not None:
        before = f"{entry.previous_scan_root_id}:{entry.previous_main_checkout_relative}"
        text += f" was {before}"
    return text


def _discovery_lines(discovery: DiscoveryReport) -> list[str]:
    if discovery.identity_error is not None:
        return [f"discovery: identity invariant violated: {discovery.identity_error}"]
    if discovery.error is not None:
        return [f"discovery: failed: {discovery.error}"]
    lines = [f"discovery: {discovery.observed_repos} repos observed ({'complete' if discovery.complete else 'INCOMPLETE'})"]
    if discovery.baseline == "none":
        lines.append("  no baseline yet: the index has no repo manifest, so nothing is reported as new")
    elif discovery.baseline == "unavailable":
        lines.append("  no baseline available: the index cannot be read, so changes cannot be compared")
    for label, entries in (
        ("new", discovery.new), ("vanished", discovery.vanished), ("ownership changed", discovery.ownership_changed),
        ("ambiguous", discovery.ambiguous),
    ):
        lines.extend(f"  {label}: {_entry_text(entry)}" for entry in entries)
    if discovery.scan_root_errors:
        lines.append("  vanished repos cannot be determined while a scan root is unreadable")
    lines.extend(f"  scan root {scan_root_id} unreadable: {message}" for scan_root_id, message in discovery.scan_root_errors)
    if discovery.git_errors:
        lines.append("  vanished repos cannot be determined while git rejects a repo")
    lines.extend(f"  git error: {_entry_text(entry)}" for entry in discovery.git_errors)
    return lines


def _ingest_error_lines(ingest_errors: IngestErrorsReport) -> list[str]:
    if ingest_errors.count <= 0:
        return []
    summary = ", ".join(f"{kind}={count}" for kind, count in sorted(ingest_errors.by_kind.items()))
    lines = [f"ingest errors: {ingest_errors.count} ({summary})"]
    for item in ingest_errors.items:
        lines.append(f"  {item.source_root_id}/{item.relative_path} [{item.error_kind}]: {item.message}")
    return lines


def render_text(report: DoctorReport) -> str:
    lines = [f"state: {report.state}" + (f" ({report.reason})" if report.reason else "")]
    lines.append(f"exit code: {exit_code(report)}")
    lines.append(f"status_generation: {report.status_generation if report.status_generation is not None else '-'}")
    lines.append(f"state_dir: {report.state_dir}")
    lines.append(f"index: {report.db_path} ({report.db_state})" + (f" error: {report.index_error}" if report.index_error else ""))
    status = report.status
    status_line = f"status.json: {status.file}"
    if status.state is not None:
        status_line += f" state={status.state}"
        if status.state == "running":
            status_line += f" operation={status.operation} heartbeat {_since(status.heartbeat_age_seconds)}"
    lines.append(status_line)
    lines.extend(_track_lines("full_sync", report.full_sync, status.file))
    lines.extend(_track_lines("incremental", report.incremental, status.file))
    pending = report.pending
    if pending is None:
        lines.append(f"pending: unreadable ({report.pending_error})")
    else:
        lines.append(
            f"pending: full_sync_work={pending.full_sync_work} incremental_work={pending.incremental_work} "
            f"requests={pending.requests} processing={pending.processing} corrupt={pending.corrupt}"
        )
    lines.extend(_wake_lines(report.wake, launcher_cannot_replace=report.wake_token_error is not None))
    if report.wake_token_error is not None:
        lines.append(report.wake_token_error)
    if report.worker_log_error is not None:
        lines.append(report.worker_log_error)
    if report.log_events:
        lines.append("recent worker log events:")
        lines.extend(f"  [{event.category}] {event.line}" for event in report.log_events)
    if report.source_roots:
        lines.append("source roots (time since last enumeration):")
        for root in report.source_roots:
            when = "never enumerated" if root.last_enum_at is None else _since(root.age_seconds)
            lines.append(f"  {root.source_root_id}: {when} ({root.last_enum_status or '-'})")
    lines.extend(_ingest_error_lines(report.ingest_errors))
    lines.extend(_discovery_lines(report.discovery))
    if report.suggestions:
        lines.append("suggestions:")
        lines.extend(f"  - {suggestion}" for suggestion in report.suggestions)
    else:
        lines.append("suggestions: none")
    return _printable("\n".join(lines))
