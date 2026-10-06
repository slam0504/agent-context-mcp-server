"""Part B sync core (spec 5.5, 6.1, 6.5, 6.2): RunResult and the three `*_locked`
functions (rebuild_locked, Task 7; reconcile_locked, Task 8; index_paths_locked, Task 9)
plus their public wrappers. Every `*_locked` function requires the caller to already
hold a WriterLease for config.local.state_dir/writer.lock -- it calls
lease.ensure_active() first and never acquires the lock itself; only the public
wrapper does that (Task 6), which is what lets Plan 2b wrap marker/request claiming and
status updates in the SAME lease instead of taking the lock twice.

Only the public wrappers decide `deferred` vs taking the lock; `*_locked` functions
never return outcome="deferred" themselves (Task 9's preflight is the one exception,
done entirely in its own wrapper before any lock is attempted).
"""
from __future__ import annotations

import datetime
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from agent_context.adapters.base import SourceFile
from agent_context.config.models import AppConfig
from agent_context.fingerprint import fingerprint_for
from agent_context.ownership.identity import RepoIdentityCollisionError
from agent_context.pipeline import (
    DuplicateSourceRootIdError,
    EnumerationResult,
    FailedDocument,
    IngestedDocument,
    PathNormalizer,
    PlannedRun,
    SourcePlan,
    enumerate_source,
    ingest_document,
    path_normalizer,
    persisted_ownership,
    plan_run,
)
from agent_context.store import schema, writer
from agent_context.store.lock import WriterLease, WriterLock, WriterLockBusy
from agent_context.store.writer import StoredDocInfo, StoredErrorInfo

RunOutcome = Literal["succeeded", "completed_with_errors", "partial", "failed", "deferred"]
ReasonCode = Literal[
    "no_index", "schema_mismatch", "schema_newer", "lock_busy", "incomplete_run",
    "config_error", "identity_collision", "transaction_failed",
]


@dataclass(frozen=True)
class RunResult:
    outcome: RunOutcome
    reason_code: ReasonCode | None
    documents_written: int
    documents_deleted: int
    ingest_errors: int
    failed_sources: tuple[str, ...]
    clean: bool
    index_generation: int | None
    message: str | None

def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _writer_lock_path(config: AppConfig) -> Path:
    return config.local.state_dir / "writer.lock"


def _checkpoint_best_effort(conn: sqlite3.Connection) -> None:
    """Spec 5.5 step 6: checkpoint is best effort for an existing DB -- an existing
    reader can legitimately make it busy, and that must never turn an already-committed
    rebuild into a reported failure."""
    try:
        conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
    except sqlite3.OperationalError:
        pass


@dataclass(frozen=True)
class _GatheredRun:
    """The output of planning + enumeration + per-document ingestion for rebuild (spec
    5.5 step 2): done entirely before any DB write transaction is opened."""

    run: PlannedRun
    normalizer: PathNormalizer
    enum_results: dict[str, EnumerationResult]
    documents: dict[str, list[IngestedDocument | FailedDocument]]


def _gather_rebuild_input(config: AppConfig) -> _GatheredRun:
    run = plan_run(config)
    normalizer = path_normalizer(run, config)
    enum_results: dict[str, EnumerationResult] = {}
    documents: dict[str, list[IngestedDocument | FailedDocument]] = {}
    for plan in run.sources:
        result = enumerate_source(plan)
        enum_results[plan.source_root_id] = result
        documents[plan.source_root_id] = [ingest_document(run, plan, f, config) for f in result.files]
    return _GatheredRun(run=run, normalizer=normalizer, enum_results=enum_results, documents=documents)


def _is_clean(run: PlannedRun, enum_results: dict[str, EnumerationResult]) -> bool:
    """Global Constraints' clean-run definition: discovery and ownership both complete,
    and every planned source enumerated without error. enumerate_source() already
    reports a required-but-missing root, an ambiguous/git_error repo, or a scan-root
    error as EnumerationResult.error (never as optional_missing=True, which is reserved
    for an absent OPTIONAL static root) -- so checking `.error is None` here already
    covers every planned_error case, with no separate check needed."""
    if not run.discovery_complete or not run.ownership_complete:
        return False
    return all(result.error is None for result in enum_results.values())


def _failed_sources(enum_results: dict[str, EnumerationResult]) -> tuple[str, ...]:
    return tuple(sorted(sid for sid, result in enum_results.items() if result.error is not None))


def _apply_all(conn: sqlite3.Connection, gathered: _GatheredRun) -> tuple[int, int]:
    documents_written = 0
    ingest_errors_count = 0
    for plan in gathered.run.sources:
        for doc in gathered.documents[plan.source_root_id]:
            if isinstance(doc, FailedDocument):
                writer.apply_failed_document(conn, doc, normalizer=gathered.normalizer)
                ingest_errors_count += 1
            else:
                writer.apply_document(conn, doc, source_kind=plan.kind, normalizer=gathered.normalizer)
                documents_written += 1
    return documents_written, ingest_errors_count


_WIPE_TABLES: tuple[str, ...] = ("ingest_errors", "derived_signals", "policy_adjustments", "chunks", "documents", "source_roots")


def _wipe_all_document_tables(conn: sqlite3.Connection) -> None:
    for table in _WIPE_TABLES:
        conn.execute(f"DELETE FROM {table}")  # noqa: S608 -- table name is the fixed allowlist above


def _rewrite_all(conn: sqlite3.Connection, gathered: _GatheredRun) -> tuple[int, int]:
    """The write half of spec 5.5 shared by rebuild's existing-DB and first-build paths,
    inside the caller's own transaction: drop the FTS sync triggers, wipe every
    document-ish table, write everything back, FTS 'rebuild', recreate the triggers,
    replace the repos manifest and source_roots rows, bump the generation and set the
    meta fields spec 5.7 assigns to a successful full-scope rebuild."""
    schema.drop_fts_triggers(conn)
    _wipe_all_document_tables(conn)
    documents_written, ingest_errors_count = _apply_all(conn, gathered)
    conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('rebuild')")
    schema.create_fts_triggers(conn)
    now = _now_iso()
    writer.update_repos(conn, gathered.run.repos, complete=True, seen_at=now)
    for plan in gathered.run.sources:
        status = "ok" if gathered.enum_results[plan.source_root_id].error is None else "error"
        writer.upsert_source_root(conn, plan.source_root_id, plan.kind, status, now)
    new_generation = writer.bump_generation(conn)
    writer.set_meta(conn, "last_clean_generation", str(new_generation))
    writer.set_meta(conn, "last_reconcile_started_at", now)
    writer.set_meta(conn, "last_reconcile_completed_at", now)
    writer.set_meta(conn, "last_reconcile_status", "succeeded" if ingest_errors_count == 0 else "completed_with_errors")
    return documents_written, ingest_errors_count


def _failed_result(
    reason_code: ReasonCode,
    message: str,
    *,
    documents_written: int = 0,
    documents_deleted: int = 0,
    ingest_errors: int = 0,
    failed_sources: tuple[str, ...] = (),
    index_generation: int | None = None,
) -> RunResult:
    return RunResult(
        outcome="failed", reason_code=reason_code, documents_written=documents_written,
        documents_deleted=documents_deleted, ingest_errors=ingest_errors, failed_sources=failed_sources,
        clean=False, index_generation=index_generation, message=message,
    )


def _current_generation(conn: sqlite3.Connection) -> int | None:
    """The generation the DB is at right now, for a failed run to report next to the
    work it already committed. None when it cannot be read (e.g. a rolled-back rebuild of
    a genuinely older schema, whose meta table has no such column)."""
    try:
        (generation,) = conn.execute("SELECT index_generation FROM meta").fetchone()
    except sqlite3.OperationalError:
        return None
    return int(generation)


def _unreadable_index_message(db_path: Path, exc: Exception) -> str | None:
    """A version we could read that merely differs is a plain version problem, and the
    exception text already says so. A file whose version cannot be read, or that is not
    in WAL mode, may not be an index of ours at all: the tool cannot tell, so it names the
    file and leaves the removal to the user instead of deleting or overwriting it."""
    if isinstance(exc, schema.SchemaMismatchError) and exc.found is not None:
        return None
    return (
        f"cannot confirm that {db_path.absolute()} is an index created by this tool "
        "(its schema version cannot be read, or it is not in WAL journal mode); "
        "once you have confirmed that, remove the file by hand and run rebuild"
    )


def _stored_schema_version(conn: sqlite3.Connection) -> int:
    """Rebuild decides "older, recreate everything" from schema_version alone: a
    genuinely older meta table need not have any of today's other columns, so
    schema.read_meta() would fail on exactly the databases rebuild exists to recover."""
    (version,) = conn.execute("SELECT schema_version FROM meta").fetchone()
    return int(version)


def _rebuild_existing_db(config: AppConfig, gathered: _GatheredRun) -> RunResult:
    try:
        conn = schema.open_writer(config.local.db_path, allow_older_for_rebuild=True)
    except schema.SchemaMismatchError as exc:
        # allow_older_for_rebuild means only a newer or an unreadable version gets here.
        # Only a version we could read and that is newer is "newer"; an unreadable one is
        # not known to be ours, so it fails closed with the database left untouched.
        newer = exc.found is not None and exc.found > schema.SCHEMA_VERSION
        message = _unreadable_index_message(config.local.db_path, exc) or str(exc)
        return _failed_result("schema_newer" if newer else "schema_mismatch", message)

    found_version = _stored_schema_version(conn)
    try:
        with writer.transaction(conn):
            if found_version < schema.SCHEMA_VERSION:
                schema.drop_all(conn)
                schema.create_schema(conn)
            documents_written, ingest_errors_count = _rewrite_all(conn, gathered)
    except Exception as exc:
        result = _failed_result("transaction_failed", str(exc), index_generation=_current_generation(conn))
        conn.close()
        return result

    new_generation = schema.read_meta(conn)["index_generation"]
    _checkpoint_best_effort(conn)
    conn.close()
    outcome: RunOutcome = "succeeded" if ingest_errors_count == 0 else "completed_with_errors"
    return RunResult(
        outcome=outcome, reason_code=None, documents_written=documents_written, documents_deleted=0,
        ingest_errors=ingest_errors_count, failed_sources=(), clean=True,
        index_generation=new_generation, message=None,
    )


def _rebuild_first_build(config: AppConfig, gathered: _GatheredRun) -> RunResult:
    temp = schema.create_temp_database(config.local.db_path)
    try:
        with writer.transaction(temp.conn):
            schema.create_schema(temp.conn)
            documents_written, ingest_errors_count = _rewrite_all(temp.conn, gathered)
        temp.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        temp.conn.close()
    except Exception as exc:
        schema.discard_temp_database(temp)
        return _failed_result("transaction_failed", str(exc))

    try:
        schema.publish_temp_database(temp, config.local.db_path)
    except (FileExistsError, RuntimeError) as exc:
        schema.discard_temp_database(temp)
        return _failed_result("transaction_failed", str(exc))

    conn = schema.open_reader(config.local.db_path)
    try:
        new_generation = schema.read_meta(conn)["index_generation"]
    finally:
        conn.close()

    outcome: RunOutcome = "succeeded" if ingest_errors_count == 0 else "completed_with_errors"
    return RunResult(
        outcome=outcome, reason_code=None, documents_written=documents_written, documents_deleted=0,
        ingest_errors=ingest_errors_count, failed_sources=(), clean=True,
        index_generation=new_generation, message=None,
    )


def rebuild_locked(config: AppConfig, lease: WriterLease) -> RunResult:
    lease.ensure_active(_writer_lock_path(config))

    try:
        gathered = _gather_rebuild_input(config)
    except (DuplicateSourceRootIdError, RepoIdentityCollisionError) as exc:
        return _failed_result("identity_collision", str(exc))

    if not _is_clean(gathered.run, gathered.enum_results):
        result = _failed_result(
            "incomplete_run", "rebuild aborted: run was not clean (discovery/ownership incomplete or a source failed to enumerate)"
        )
        return replace(result, failed_sources=_failed_sources(gathered.enum_results))

    if config.local.db_path.exists():
        return _rebuild_existing_db(config, gathered)
    return _rebuild_first_build(config, gathered)


def rebuild(config: AppConfig, *, wait_seconds: float = 0.0) -> RunResult:
    lock_path = _writer_lock_path(config)
    try:
        with WriterLock(lock_path, wait_seconds=wait_seconds) as lease:
            return rebuild_locked(config, lease)
    except WriterLockBusy:
        return RunResult(
            outcome="deferred", reason_code="lock_busy", documents_written=0, documents_deleted=0,
            ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="writer lock busy",
        )


class _TransactionFailed(RuntimeError):
    """Internal signal: one of reconcile's or index_paths' own transactions raised.
    Caught once at the top of reconcile_locked / index_paths_locked and mapped to
    outcome=failed/transaction_failed -- transactions already committed earlier in the
    same run stay committed (spec 6.5 point 5: each document is its own transaction),
    only the one that actually failed rolled back."""


@contextmanager
def _guarded_transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """writer.transaction() whose failure is always reported as _TransactionFailed.
    Only the transaction section is wrapped: planning, enumeration and ingestion run
    outside it, so a bug in those still surfaces as the exception it is."""
    try:
        with writer.transaction(conn):
            yield
    except _TransactionFailed:
        raise
    except Exception as exc:
        raise _TransactionFailed(str(exc)) from exc


def _deferred_result(reason_code: ReasonCode, message: str | None = None) -> RunResult:
    return RunResult(
        outcome="deferred", reason_code=reason_code, documents_written=0, documents_deleted=0,
        ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message=message,
    )


def _deferred_schema_mismatch(db_path: Path, exc: Exception) -> RunResult:
    """reconcile and the incremental runs never migrate or replace an index: any version
    or journal mismatch, or an unreadable file, is deferred to rebuild (spec 6.2 point 4)."""
    return _deferred_result("schema_mismatch", _unreadable_index_message(db_path, exc))


def _select_reconcile_candidates(
    plan: SourcePlan, files: tuple[SourceFile, ...], stored: dict[str, StoredDocInfo], errored: dict[str, StoredErrorInfo],
    run: PlannedRun, config: AppConfig,
) -> tuple[list[SourceFile], frozenset[str]]:
    """spec 6.5 step 3 candidate selection for one cleanly-enumerated source: new, or
    (mtime_ns, size) changed, or ingest_fingerprint changed, OR (spec 3.7's path-hint
    recompute gate) the adapter emits_path_hints -- that last group is unconditional,
    independent of mtime/size/fingerprint, so the gate below can compare its actual
    re-ingested result against what is stored. Vanished = stored but not in `files`;
    deleting those is unconditional for a cleanly-enumerated source (spec 6.5 point 6),
    never gated by can_remove_vanished -- that gate is about REMOVING A WHOLE SOURCE
    whose SourcePlan itself vanished, a different granularity entirely. A path that only has
    an ingest_errors row (`errored`) is stored state too: it vanishes with its file."""
    candidates: list[SourceFile] = []
    current_paths: set[str] = set()
    for f in files:
        current_paths.add(f.relative_path)
        if plan.adapter.emits_path_hints:
            candidates.append(f)
            continue
        info = stored.get(f.relative_path)
        if info is None or info.size != f.size or info.mtime_ns != f.mtime_ns:
            candidates.append(f)
            continue
        if info.ingest_fingerprint != fingerprint_for(plan, f, run, config):
            candidates.append(f)
    vanished = (stored.keys() | errored.keys()) - current_paths
    return candidates, vanished


def _unchanged_path_hint_doc(doc: IngestedDocument, info: StoredDocInfo | None, normalizer: PathNormalizer) -> bool:
    """spec 3.7's write-skip half of the path-hint recompute gate: a freshly re-ingested
    emits_path_hints document is "unchanged" only if content_hash, ingest_fingerprint AND
    all three persisted_ownership() fields exactly match what's already stored --
    comparison must go through the SAME shared normalization writer.apply_document()
    uses, never a second, independently-drifting comparison rule."""
    if info is None:
        return False
    persisted = persisted_ownership(doc, normalizer)
    return (
        info.content_hash == doc.parsed.content_hash
        and info.ingest_fingerprint == doc.ingest_fingerprint
        and info.project_id == persisted.project_id
        and info.ownership_status == persisted.ownership_status
        and info.ownership_evidence == persisted.ownership_evidence
    )


def _apply_one_candidate(
    conn: sqlite3.Connection, doc: IngestedDocument | FailedDocument, plan: SourcePlan, normalizer: PathNormalizer,
    stored_error: StoredErrorInfo | None,
) -> Literal["written", "error"]:
    """One document, one transaction, one generation bump (Global Constraints: every
    transaction that changes documents/chunks/policy_adjustments/derived_signals/
    ingest_errors bumps meta.index_generation before commit). A failure identical to the
    stored one changes nothing, so it writes and bumps nothing."""
    if isinstance(doc, FailedDocument) and writer.failed_document_unchanged(stored_error, doc, normalizer):
        return "error"
    with _guarded_transaction(conn):
        if isinstance(doc, FailedDocument):
            writer.apply_failed_document(conn, doc, normalizer=normalizer)
            writer.bump_generation(conn)
            return "error"
        writer.apply_document(conn, doc, source_kind=plan.kind, normalizer=normalizer)
        writer.bump_generation(conn)
        return "written"


def _delete_one_document(conn: sqlite3.Connection, source_root_id: str, relative_path: str) -> int:
    """Removes the identity's documents row and/or ingest_errors row. Returns the number
    of documents rows removed: RunResult.documents_deleted counts documents only."""
    with _guarded_transaction(conn):
        (documents,) = conn.execute(
            "SELECT COUNT(*) FROM documents WHERE source_root_id = ? AND relative_path = ?",
            (source_root_id, relative_path),
        ).fetchone()
        writer.delete_document(conn, source_root_id, relative_path)
        writer.bump_generation(conn)
        return documents


def _delete_one_vanished_source(conn: sqlite3.Connection, source_root_id: str) -> int:
    with _guarded_transaction(conn):
        (documents,) = conn.execute("SELECT COUNT(*) FROM documents WHERE source_root_id = ?", (source_root_id,)).fetchone()
        (errors,) = conn.execute("SELECT COUNT(*) FROM ingest_errors WHERE source_root_id = ?", (source_root_id,)).fetchone()
        writer.delete_source(conn, source_root_id)
        if documents + errors:
            writer.bump_generation(conn)
        return documents


def _run_incomplete(run: PlannedRun) -> bool:
    """Discovery or ownership resolution did not cover everything this run needed: the
    run can never be reported as a clean success, even when no enumerated source failed
    (e.g. a broken scan root that no discovered source happens to reference)."""
    return not run.discovery_complete or not run.ownership_complete


def _record_observed_manifest(
    conn: sqlite3.Connection, run: PlannedRun, plans: Sequence[SourcePlan], enum_results: dict[str, EnumerationResult]
) -> None:
    """Writes the manifest rows (source_roots for every source this run actually
    enumerated, and the repos it observed) in a transaction of their own BEFORE the first
    document transaction. They do not change searchable state, so they never bump the
    generation; writing them first means a later per-document failure cannot leave
    committed documents whose source or repo row is missing. Upsert only -- removals wait
    for the run's final transaction, once the whole run is known to be complete."""
    now = _now_iso()
    with _guarded_transaction(conn):
        writer.update_repos(conn, run.repos, complete=False, seen_at=now)
        for plan in plans:
            status = "ok" if enum_results[plan.source_root_id].error is None else "error"
            writer.upsert_source_root(conn, plan.source_root_id, plan.kind, status, now)


def reconcile_locked(config: AppConfig, lease: WriterLease, *, sources: Sequence[str] | None = None) -> RunResult:
    lease.ensure_active(_writer_lock_path(config))

    db_path = config.local.db_path
    if not db_path.exists():
        return RunResult(
            outcome="deferred", reason_code="no_index", documents_written=0, documents_deleted=0,
            ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message=None,
        )
    try:
        # reconcile never migrates a schema (only rebuild does) -- allow_older_for_rebuild
        # stays False, so EITHER an older or a newer on-disk schema defers here.
        conn = schema.open_writer(db_path)
    except schema.SchemaMismatchError as exc:
        return _deferred_schema_mismatch(db_path, exc)

    started_at = _now_iso()
    documents_written = 0
    documents_deleted = 0
    ingest_errors_count = 0
    failed_sources: tuple[str, ...] = ()
    try:
        try:
            run = plan_run(config)
        except (DuplicateSourceRootIdError, RepoIdentityCollisionError) as exc:
            conn.close()
            return _failed_result("identity_collision", str(exc))

        known_ids = {plan.source_root_id for plan in run.sources}
        if sources is not None:
            unknown = sorted(set(sources) - known_ids)
            if unknown:
                conn.close()
                return _failed_result("config_error", f"unknown source_root_id(s) requested: {unknown}")
            selected = [plan for plan in run.sources if plan.source_root_id in set(sources)]
        else:
            selected = list(run.sources)

        normalizer = path_normalizer(run, config)

        enum_results = {plan.source_root_id: enumerate_source(plan) for plan in selected}
        failed_source_ids = [sid for sid, result in enum_results.items() if result.error is not None]
        failed_sources = tuple(sorted({*failed_source_ids, *run.scan_root_errors}))
        _record_observed_manifest(conn, run, selected, enum_results)

        for plan in selected:
            enum_result = enum_results[plan.source_root_id]
            if enum_result.error is not None:
                continue

            stored = writer.stored_documents(conn, plan.source_root_id)
            errored = writer.stored_errors(conn, plan.source_root_id)
            candidates, vanished = _select_reconcile_candidates(plan, enum_result.files, stored, errored, run, config)

            for f in candidates:
                doc = ingest_document(run, plan, f, config)
                if isinstance(doc, IngestedDocument) and plan.adapter.emits_path_hints and _unchanged_path_hint_doc(doc, stored.get(f.relative_path), normalizer):
                    continue
                kind = _apply_one_candidate(conn, doc, plan, normalizer, errored.get(f.relative_path))
                if kind == "written":
                    documents_written += 1
                else:
                    ingest_errors_count += 1

            for relative_path in sorted(vanished):
                documents_deleted += _delete_one_document(conn, plan.source_root_id, relative_path)

        incomplete = bool(failed_source_ids) or _run_incomplete(run)
        clean = sources is None and not incomplete
        # One definition on purpose: a source that is merely absent from this run's plan
        # is only provably gone when every other source was enumerated, so any listing
        # failure (not just discovery or repo errors) must keep removals off.
        can_remove_vanished = clean

        if can_remove_vanished:
            planned_ids = {plan.source_root_id for plan in run.sources}
            for stale_id in sorted(writer.stored_source_root_ids(conn) - planned_ids):
                documents_deleted += _delete_one_vanished_source(conn, stale_id)

        now = _now_iso()
        with _guarded_transaction(conn):
            if can_remove_vanished:
                writer.update_repos(conn, run.repos, complete=True, seen_at=now)
            if clean:
                current_generation = conn.execute("SELECT index_generation FROM meta").fetchone()[0]
                writer.set_meta(conn, "last_clean_generation", str(current_generation))
            writer.set_meta(conn, "last_reconcile_started_at", started_at)
            writer.set_meta(conn, "last_reconcile_completed_at", now)
            status_value = "succeeded" if not incomplete and ingest_errors_count == 0 else (
                "partial" if incomplete else "completed_with_errors"
            )
            writer.set_meta(conn, "last_reconcile_status", status_value)
    except _TransactionFailed as exc:
        result = _failed_result(
            "transaction_failed", str(exc), documents_written=documents_written, documents_deleted=documents_deleted,
            ingest_errors=ingest_errors_count, failed_sources=failed_sources, index_generation=_current_generation(conn),
        )
        conn.close()
        return result
    except Exception:
        conn.close()
        raise

    new_generation = schema.read_meta(conn)["index_generation"]
    _checkpoint_best_effort(conn)
    conn.close()

    if incomplete:
        outcome: RunOutcome = "partial"
    elif ingest_errors_count > 0:
        outcome = "completed_with_errors"
    else:
        outcome = "succeeded"

    return RunResult(
        outcome=outcome, reason_code=None, documents_written=documents_written, documents_deleted=documents_deleted,
        ingest_errors=ingest_errors_count, failed_sources=failed_sources, clean=clean,
        index_generation=new_generation, message=None,
    )


def reconcile(config: AppConfig, *, sources: Sequence[str] | None = None, wait_seconds: float = 0.0) -> RunResult:
    lock_path = _writer_lock_path(config)
    try:
        with WriterLock(lock_path, wait_seconds=wait_seconds) as lease:
            return reconcile_locked(config, lease, sources=sources)
    except WriterLockBusy:
        return RunResult(
            outcome="deferred", reason_code="lock_busy", documents_written=0, documents_deleted=0,
            ingest_errors=0, failed_sources=(), clean=False, index_generation=None, message="writer lock busy",
        )
