"""The wake decision shared by every automatic trigger (C21): launchers, the re-check after a
writer releases its lock, UserPromptSubmit and a timed-out worker's hand-over all ask the
same question -- is there pending work whose track is past its backoff, on a usable index? --
and then run the wake-token protocol. It only reads and creates the token (spec 6.4), so a
hook can import it without loading the sync core."""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from agent_context.runtime.observe import DbState, classify_db, due_tracks, is_fatal, writer_is_running
from agent_context.runtime.pending import create_request, pending_request_covers, pending_summary
from agent_context.runtime.statefiles import Clock, StateLayout
from agent_context.runtime.status import StatusCorruptError, StatusUnreadableError, read_status
from agent_context.runtime.wake import LaunchOutcome, Spawner, try_launch

if TYPE_CHECKING:
    from agent_context.config.models import AppConfig


def wake_if_due(
    config: AppConfig, layout: StateLayout, spawner: Spawner, *, clock: Clock, log: Callable[[str], None] | None = None,
) -> LaunchOutcome | None:
    """None when nothing is due. An unreadable state directory is reported to `log` and also
    means "nothing to do now", and so does a wake lock or token that cannot be used: the next
    trigger looks again, and a caller that has already finished a run keeps that run's outcome.

    A status.json that was read but cannot be parsed is itself due work (spec 6.7): one worker
    is started to repair it even with nothing pending, unless the index is fatal. A status.json
    that cannot be read at all is not: its content is unknown, and only a parse failure may be
    rebuilt."""
    try:
        try:
            status, corrupt = read_status(layout), False
        except StatusUnreadableError:
            status, corrupt = None, False
        except StatusCorruptError:
            status, corrupt = None, True
        db_state = classify_db(config.local.db_path)
        now = clock.now()
        # The census parses every pending request, so the answers that need none come first.
        if is_fatal(db_state) or writer_is_running(status, now):
            return None
        due = frozenset() if corrupt else due_tracks(pending_summary(layout), status, db_state, now=now)
    except OSError as exc:
        if log is not None:
            log(f"cannot inspect pending work: {exc!r}")
        return None
    if not (corrupt or due):
        return None
    try:
        return try_launch(layout, config.local.wake, spawner, clock=clock, log=log)
    except OSError as exc:
        if log is not None:
            log(f"cannot launch a worker: {exc!r}")
        return None


def ensure_full_sync_request(layout: StateLayout, db_state: DbState, clock: Clock) -> None:
    """The request a missing or older index is owed (C5): a first build for `missing`, an
    upgrade rebuild for `older`. Nothing for any other state, and nothing new when a pending
    request already covers it (a duplicate would be merged harmlessly, but a burst of hooks
    during a backoff should not pile up files)."""
    if db_state == "missing":
        operation, reason = "reconcile", "no_index"
    elif db_state == "older":
        operation, reason = "rebuild", "schema_mismatch"
    else:
        return
    if not pending_request_covers(layout, operation):
        create_request(layout, operation=operation, scope="all", sources=(), reasons=(reason,), clock=clock)
