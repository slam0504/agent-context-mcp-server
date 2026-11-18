"""One read-only snapshot of the index, and the freshness observed beside it (spec 4.3 item 3,
5.4 reader side, 6.7, 7.5).

Nothing here writes the database, takes a lock, or touches a state file: the connection comes
from schema.open_reader, and freshness only reads through runtime.observe / runtime.pending.
Error messages carry a reason code and never a path.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from agent_context.config.models import AppConfig
from agent_context.query.errors import INDEX_UNAVAILABLE, QueryError
from agent_context.runtime.observe import observe
from agent_context.runtime.pending import pending_summary
from agent_context.runtime.statefiles import Clock, StateLayout
from agent_context.store import schema


@dataclass(frozen=True)
class Freshness:
    observed_state: str
    reason: str | None
    index_generation: int
    last_clean_generation: int | None
    last_reconcile_completed_at: str | None
    pending_work: int | None
    stale: bool


def _unavailable(reason: str) -> QueryError:
    return QueryError(INDEX_UNAVAILABLE, f"index unavailable: {reason}")


@contextmanager
def read_snapshot(db_path: Path) -> Iterator[tuple[sqlite3.Connection, Mapping[str, object]]]:
    """Open the index read-only and hold ONE read transaction for both the meta row and every
    query the caller runs, so a writer committing in between cannot make them disagree."""
    # open_reader would raise an unhelpful sqlite error for a missing file, and the existence
    # probe must not create anything (mode=ro never does).
    if not db_path.is_file():
        raise _unavailable("no_index")
    try:
        conn = schema.open_reader(db_path)
    except schema.SchemaMismatchError as exc:
        found = exc.found
        raise _unavailable("schema_newer" if found is not None and found > exc.expected else "schema_mismatch") from None
    except schema.JournalModeError:
        raise _unavailable("schema_mismatch") from None
    except sqlite3.Error:
        # Intentional: any other unreadable or corrupt database maps to no_index, because spec 7.5
        # defines only no_index, schema_mismatch and schema_newer.
        raise _unavailable("no_index") from None
    try:
        conn.execute("BEGIN")
        meta = schema.read_meta(conn)
        yield conn, meta
    finally:
        try:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        finally:
            conn.close()


def observe_freshness(
    config: AppConfig, layout: StateLayout, meta: Mapping[str, object], *, clock: Clock
) -> Freshness:
    generation = int(meta["index_generation"])  # type: ignore[call-overload]
    last_clean = meta["last_clean_generation"]
    completed_at = meta["last_reconcile_completed_at"]

    def build(state: str, reason: str | None, pending_work: int | None) -> Freshness:
        return Freshness(
            state, reason, generation,
            None if last_clean is None else int(last_clean),  # type: ignore[call-overload]
            None if completed_at is None else str(completed_at),
            pending_work, state != "clean",
        )

    try:
        observation = observe(config, layout, clock=clock)
        summary = pending_summary(layout)
    except OSError:
        return build("failed", "state_unreadable", None)
    return build(observation.state, observation.reason, summary.full_sync_work + summary.incremental_work)
