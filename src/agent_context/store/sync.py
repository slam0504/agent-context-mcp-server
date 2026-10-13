"""Sync core (spec 5.5, 6.1, 6.2, 6.5): RunResult, the `*_locked` functions (rebuild,
reconcile, index paths/identities) and their public wrappers. Every `*_locked` function
requires the caller to already hold a WriterLease for config.local.state_dir/writer.lock:
it calls lease.ensure_active() first and never acquires the lock itself, so a caller can
run several steps under the SAME lease. The wrappers take the lock and report
outcome="deferred" when it is busy; the incremental wrappers also defer on a missing or
mismatched index, via a read-only preflight before any lock is attempted.
"""
from __future__ import annotations

import datetime
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from agent_context.adapters.base import SourceFile
from agent_context.config.models import AppConfig
from agent_context.fingerprint import fingerprint_for
from agent_context.ownership.identity import RepoIdentityCollisionError
from agent_context.ownership.slug import canonical_path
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
    # (source_root_id, relative_path) of every claimed target positively finished, sorted
    # and unique. A caller deletes exactly these markers and keeps the rest, so an identity
    # missing here must mean "not processed", never "nothing to do". Only the incremental
    # runs fill it; a failed run leaves it empty because every claimed marker goes back
    # (re-running is safe).
    processed: tuple[tuple[str, str], ...] = ()
    # Requested source ids that the current plan does not contain, sorted and unique. Filled
    # by reconcile_locked(skip_unknown_sources=True) and by a successful clean full-scope run
    # given requested_sources, and only after a complete error-free discovery and ownership;
    # they were dropped, not failed.
    skipped_sources: tuple[str, ...] = ()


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
    """Clean run: discovery and ownership both complete, and every planned source
    enumerated without error. enumerate_source() reports a required-but-missing root, an
    ambiguous/git_error repo, or a scan-root error as EnumerationResult.error (never as
    optional_missing, which is reserved for an absent OPTIONAL static root), so
    `.error is None` already covers every planned_error case."""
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


def rebuild_locked(config: AppConfig, lease: WriterLease, *, requested_sources: Sequence[str] | None = None) -> RunResult:
    """`requested_sources` is for a caller that holds stored source-scoped requests which this
    full-scope run is about to satisfy: the ids among them that are not in the plan are reported
    in `skipped_sources`. A rebuild only succeeds on a clean run (discovery and ownership
    complete), so on success those ids are provably gone. Default behaviour is unchanged."""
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
        result = _rebuild_existing_db(config, gathered)
    else:
        result = _rebuild_first_build(config, gathered)
    if requested_sources is not None and result.outcome in ("succeeded", "completed_with_errors"):
        known = {plan.source_root_id for plan in gathered.run.sources}
        result = replace(result, skipped_sources=tuple(sorted(set(requested_sources) - known)))
    return result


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
    """Internal signal: one of the run's own transactions raised. Mapped once, at the top
    of each `*_locked` function, to outcome=failed/transaction_failed. Transactions
    committed earlier in the same run stay committed (spec 6.5 point 5: each document is
    its own transaction); only the one that failed rolled back."""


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
    (mtime_ns, size) changed, or ingest_fingerprint changed, or the adapter
    emits_path_hints (spec 3.7: unconditional, so the recompute gate can compare the
    re-ingested result with what is stored). Vanished = stored but not in `files`; those
    are deleted unconditionally (spec 6.5 point 6), unlike a whole vanished SOURCE, which
    reconcile_locked removes only after a clean run. A path that only has an ingest_errors
    row (`errored`) is stored state too: it vanishes with its file."""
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
    """spec 3.7's write-skip half of the path-hint recompute gate: a re-ingested
    emits_path_hints document is unchanged only if content_hash, ingest_fingerprint and
    all three persisted_ownership() fields match what is stored. The comparison goes
    through the same normalization writer.apply_document() uses, so the two cannot drift."""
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
    """One document, one transaction, one generation bump: every transaction that changes
    searchable state bumps meta.index_generation before commit. A failure identical to the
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


def _incomplete_message(run: PlannedRun) -> str:
    """Why `_run_incomplete(run)` holds, for a partial run that has no failed source to point at. Counts only, in a
    fixed order (discovery, then ownership), so the text is deterministic and carries no path. A cause without a
    count of its own keeps the plain words."""
    parts: list[str] = []
    if not run.discovery_complete:
        causes = []
        rejected = sum(1 for repo in run.repos if repo.status == "git_error")
        if rejected:
            causes.append(f"Git rejected {rejected} repo(s)")
        if run.scan_root_errors:
            causes.append(f"{len(run.scan_root_errors)} scan root(s) unreadable")
        parts.append("discovery incomplete" + (f": {', '.join(causes)}" if causes else ""))
    if not run.ownership_complete:
        parts.append("ownership incomplete" + (f": {len(run.slug_index_errors)} slug index error(s)" if run.slug_index_errors else ""))
    return "; ".join(parts)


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


def reconcile_locked(
    config: AppConfig, lease: WriterLease, *, sources: Sequence[str] | None = None, skip_unknown_sources: bool = False,
    requested_sources: Sequence[str] | None = None,
) -> RunResult:
    """`skip_unknown_sources` is for a caller that holds a stored source-scoped request: a source
    that has left the plan since the request was written can never be reconciled, so it is
    skipped and reported in `skipped_sources` instead of failing the run with config_error (the
    default, unchanged). The known sources run normally; if none is known nothing is
    reconciled, the run is `succeeded` and index_generation does not move.

    "Not in the plan" only proves "gone" when discovery and ownership finished (spec 3.3: old
    sources may be dropped only after a complete, error-free discovery -- the same test that
    gates removing vanished sources below). Otherwise an unknown id may merely be hidden by a
    scan root that cannot be read right now: it is NOT skipped, it is reported in
    `failed_sources`, the run is `partial` and the caller keeps its request.

    `requested_sources` serves a full-scope run (sources=None) that satisfies stored
    source-scoped requests: on a clean run the ids among them that are not in the plan are
    reported in `skipped_sources`."""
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
        skipped_sources: tuple[str, ...] = ()
        unresolved_sources: tuple[str, ...] = ()
        if sources is not None:
            unknown = sorted(set(sources) - known_ids)
            if unknown and not skip_unknown_sources:
                conn.close()
                return _failed_result("config_error", f"unknown source_root_id(s) requested: {unknown}")
            if unknown and _run_incomplete(run):
                unresolved_sources = tuple(unknown)
            else:
                skipped_sources = tuple(unknown)
            selected = [plan for plan in run.sources if plan.source_root_id in set(sources)]
            if unknown and not selected:
                generation = schema.read_meta(conn)["index_generation"]
                conn.close()
                if unresolved_sources:
                    return RunResult(
                        outcome="partial", reason_code=None, documents_written=0, documents_deleted=0, ingest_errors=0,
                        failed_sources=unresolved_sources, clean=False, index_generation=generation,
                        message=f"discovery is incomplete, so the requested source_root_id(s) cannot be told apart from gone ones: {list(unresolved_sources)}",
                    )
                return RunResult(
                    outcome="succeeded", reason_code=None, documents_written=0, documents_deleted=0, ingest_errors=0,
                    failed_sources=(), clean=False, index_generation=generation,
                    message=f"none of the requested source_root_id(s) is in the current plan: {unknown}",
                    skipped_sources=skipped_sources,
                )
        else:
            selected = list(run.sources)

        normalizer = path_normalizer(run, config)

        enum_results = {plan.source_root_id: enumerate_source(plan) for plan in selected}
        failed_source_ids = [sid for sid, result in enum_results.items() if result.error is not None]
        failed_sources = tuple(sorted({*failed_source_ids, *run.scan_root_errors, *unresolved_sources}))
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
        if clean and requested_sources is not None:
            skipped_sources = tuple(sorted(set(requested_sources) - known_ids))
        # A source absent from this run's plan is only provably gone when every other
        # source was enumerated, so any listing failure must keep removals off.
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

    # With no enumerated source failing, the incomplete discovery or ownership is the only cause, and nothing else
    # in the result says so (failed_sources stays as it is: it names sources, not causes).
    message = _incomplete_message(run) if incomplete and not failed_source_ids and not unresolved_sources else None
    return RunResult(
        outcome=outcome, reason_code=None, documents_written=documents_written, documents_deleted=documents_deleted,
        ingest_errors=ingest_errors_count, failed_sources=failed_sources, clean=clean,
        index_generation=new_generation, message=message, skipped_sources=skipped_sources,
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


def _resolve_target_path(path: Path, cwd: Path) -> Path | None:
    """Resolves a hook-supplied path against the hook's own `cwd`, never this process's
    (spec 6.2 point 2). A missing path is canonicalized at its nearest existing ancestor
    and the missing segments are reattached. Returns None (fail closed) if no ancestor
    can be stat'd or resolved."""
    absolute = path if path.is_absolute() else (cwd / path)
    current = absolute
    missing_segments: list[str] = []
    while True:
        try:
            current.lstat()
            break
        except OSError:
            parent = current.parent
            if parent == current:
                return None
            missing_segments.append(current.name)
            current = parent
    try:
        resolved_ancestor = canonical_path(current, strict=True)
    except OSError:
        return None
    for segment in reversed(missing_segments):
        resolved_ancestor = resolved_ancestor / segment
    return resolved_ancestor


Identity = tuple[str, str]


@dataclass(frozen=True)
class _Claim:
    """What one incremental run is answerable for. `claimed` is every document identity the
    caller handed over or the given paths map to; the run is `succeeded` only when all of
    them end up processed. `targets` are the claimed identities whose source can be
    enumerated, `blocked_sources` the sources that already make a claimed identity
    unprocessable. `found_at` (raw paths only) is where each identity's path really is."""

    claimed: frozenset[Identity]
    targets: dict[Identity, SourcePlan]
    blocked_sources: frozenset[str]
    found_at: dict[Identity, Path]


def _claim_resolved_path(run: PlannedRun, resolved: Path) -> _Claim:
    """The identities one already-resolved canonical path maps to under `run`'s plan."""
    claimed: set[Identity] = set()
    targets: dict[Identity, SourcePlan] = {}
    blocked: set[str] = set()
    found_at: dict[Identity, Path] = {}
    for plan in run.sources:
        if plan.root_path is None:
            continue
        canonical_root = canonical_path(plan.root_path, strict=False)
        try:
            relative = resolved.relative_to(canonical_root).as_posix()
        except ValueError:
            continue  # this path is not under this plan's root at all
        identity = (plan.source_root_id, relative)
        claimed.add(identity)
        found_at[identity] = resolved
        if plan.planned_error is not None:
            blocked.add(plan.source_root_id)  # fail closed for THIS plan only
        else:
            targets.setdefault(identity, plan)
    return _Claim(frozenset(claimed), targets, frozenset(blocked), found_at)


def _merge_claims(claims: Iterable[_Claim]) -> _Claim:
    claimed: set[Identity] = set()
    targets: dict[Identity, SourcePlan] = {}
    blocked: set[str] = set()
    found_at: dict[Identity, Path] = {}
    for claim in claims:
        claimed |= claim.claimed
        for identity, plan in claim.targets.items():
            targets.setdefault(identity, plan)
        blocked |= claim.blocked_sources
        found_at.update(claim.found_at)
    return _Claim(frozenset(claimed), targets, frozenset(blocked), found_at)


def _claim_raw_paths(run: PlannedRun, paths: Sequence[Path], cwd: Path) -> _Claim:
    """Raw path layer (spec 6.2 point 2): a path that cannot be resolved, or that lies
    outside every root of this plan, claims nothing. One path can map to several sources
    (equal or nested roots); every identity is claimed once, however many spellings
    (repeats, symlinks) name the same file."""
    resolved_paths = (_resolve_target_path(Path(raw_path), cwd) for raw_path in paths)
    return _merge_claims(_claim_resolved_path(run, resolved) for resolved in resolved_paths if resolved is not None)


def _claim_identities(run: PlannedRun, identities: Sequence[Identity]) -> _Claim:
    """Identity layer (spec 6.6): every identity the caller hands over is a claim. One whose
    source is gone, has a planned_error or has no root_path stays unprocessed even when
    another overlapping source covers the same file on disk."""
    plans = {plan.source_root_id: plan for plan in run.sources}
    claimed: set[Identity] = set()
    targets: dict[Identity, SourcePlan] = {}
    blocked: set[str] = set()
    for source_root_id, relative_path in identities:
        identity = (source_root_id, relative_path)
        claimed.add(identity)
        plan = plans.get(source_root_id)
        if plan is None or plan.planned_error is not None or plan.root_path is None:
            blocked.add(source_root_id)
        else:
            targets[identity] = plan
    return _Claim(frozenset(claimed), targets, frozenset(blocked), {})


def _exists_on_disk(path: Path | None) -> bool:
    if path is None:
        return False
    try:
        path.lstat()
    except OSError:
        return False
    return True


@dataclass(frozen=True)
class _IndexRun:
    """What _run_index_claim hands back: the RunResult plus, only when the run got as far as
    processing, the facts a per-path verdict (index_marker_paths_locked) needs."""

    result: RunResult
    run: PlannedRun | None = None
    processed: frozenset[Identity] = frozenset()
    not_a_document: frozenset[Identity] = frozenset()


def _index_claim_locked(config: AppConfig, lease: WriterLease, claim_for: Callable[[PlannedRun], _Claim]) -> RunResult:
    return _run_index_claim(config, lease, claim_for).result


def _run_index_claim(config: AppConfig, lease: WriterLease, claim_for: Callable[[PlannedRun], _Claim]) -> _IndexRun:
    """The processing core behind index_paths_locked and index_identities_locked (spec 6.6).
    The outcome depends only on the claim: `succeeded` when every claimed identity was
    processed (written, deleted, unchanged, or recorded in ingest_errors), `partial` when
    some could not be (source failed to list, has a planned_error, or is not in this
    plan). Discovery/ownership gaps that touch no claim are reconcile's business.

    The wrapper's preflight ran before the lock was taken, so a DB rebuilt in between is
    still reported as deferred instead of raising."""
    lease.ensure_active(_writer_lock_path(config))
    db_path = config.local.db_path
    try:
        conn = schema.open_writer(db_path)
    except FileNotFoundError:
        return _IndexRun(_deferred_result("no_index"))
    except schema.SchemaMismatchError as exc:
        return _IndexRun(_deferred_schema_mismatch(db_path, exc))

    documents_written = 0
    documents_deleted = 0
    ingest_errors_count = 0
    try:
        try:
            run = plan_run(config)
        except (DuplicateSourceRootIdError, RepoIdentityCollisionError) as exc:
            conn.close()
            return _IndexRun(_failed_result("identity_collision", str(exc)))

        normalizer = path_normalizer(run, config)
        claim = claim_for(run)

        enum_cache: dict[str, EnumerationResult] = {}
        plans_by_id: dict[str, SourcePlan] = {}
        for plan in claim.targets.values():
            if plan.source_root_id not in enum_cache:
                enum_cache[plan.source_root_id] = enumerate_source(plan)
                plans_by_id[plan.source_root_id] = plan
        if enum_cache:
            _record_observed_manifest(conn, run, list(plans_by_id.values()), enum_cache)

        processed: set[Identity] = set()
        not_a_document: set[Identity] = set()
        unlistable_sources: set[str] = set()
        stored_cache: dict[str, tuple[dict[str, StoredDocInfo], dict[str, StoredErrorInfo]]] = {}
        for identity, plan in claim.targets.items():
            _, relative = identity
            enum_result = enum_cache[plan.source_root_id]
            if enum_result.error is not None:
                unlistable_sources.add(plan.source_root_id)  # fail closed: root could not be listed right now
                continue

            if plan.source_root_id not in stored_cache:
                stored_cache[plan.source_root_id] = (
                    writer.stored_documents(conn, plan.source_root_id),
                    writer.stored_errors(conn, plan.source_root_id),
                )
            stored, errored = stored_cache[plan.source_root_id]

            match = next((f for f in enum_result.files if f.relative_path == relative), None)
            if match is None:
                if relative in stored or relative in errored:
                    documents_deleted += _delete_one_document(conn, plan.source_root_id, relative)
                elif _exists_on_disk(claim.found_at.get(identity)):
                    # A raw path that is on disk but that the adapter neither lists nor
                    # stored (exclude hit, include mismatch): outside the whitelist, so it
                    # has no document identity to report (spec 6.2 point 2).
                    not_a_document.add(identity)
                    continue
                processed.add(identity)
                continue

            doc = ingest_document(run, plan, match, config)
            if isinstance(doc, IngestedDocument) and plan.adapter.emits_path_hints and _unchanged_path_hint_doc(doc, stored.get(relative), normalizer):
                processed.add(identity)
                continue
            kind = _apply_one_candidate(conn, doc, plan, normalizer, errored.get(relative))
            if kind == "written":
                documents_written += 1
            else:
                ingest_errors_count += 1
            processed.add(identity)
    except _TransactionFailed as exc:
        result = _failed_result(
            "transaction_failed", str(exc), documents_written=documents_written, documents_deleted=documents_deleted,
            ingest_errors=ingest_errors_count, index_generation=_current_generation(conn),
        )
        conn.close()
        return _IndexRun(result)
    except Exception:
        conn.close()
        raise

    new_generation = schema.read_meta(conn)["index_generation"]
    _checkpoint_best_effort(conn)
    conn.close()

    unprocessed = claim.claimed - processed - not_a_document
    result = RunResult(
        outcome="partial" if unprocessed else "succeeded", reason_code=None,
        documents_written=documents_written, documents_deleted=documents_deleted, ingest_errors=ingest_errors_count,
        failed_sources=tuple(sorted(claim.blocked_sources | unlistable_sources)), clean=False, index_generation=new_generation,
        message=f"{len(unprocessed)} claimed document(s) could not be processed" if unprocessed else None,
        processed=tuple(sorted(processed)),
    )
    return _IndexRun(result, run, frozenset(processed), frozenset(not_a_document))


def index_paths_locked(config: AppConfig, lease: WriterLease, paths: Sequence[Path], *, cwd: Path) -> RunResult:
    """Raw path layer: maps hook-supplied paths to identities of the current plan, then
    hands them to the shared core. The wrapper's preflight (spec 6.2 point 4) has already
    required the DB to exist with a matching schema."""
    return _index_claim_locked(config, lease, lambda run: _claim_raw_paths(run, paths, cwd))


def index_identities_locked(config: AppConfig, lease: WriterLease, identities: Sequence[Identity]) -> RunResult:
    """Identity layer: the same core, but every identity handed over is a claim, so
    `processed` is a positive statement about exactly those identities."""
    return _index_claim_locked(config, lease, lambda run: _claim_identities(run, identities))


@dataclass(frozen=True)
class MarkerPathsResult:
    """index_marker_paths_locked's answer. `completed_paths` and `unresolved_paths` partition
    the input: a marker may be deleted only if its path is in the first set. `claims`
    (path -> identities it maps to) is diagnostic only."""

    result: RunResult
    completed_paths: frozenset[Path]
    unresolved_paths: frozenset[Path]
    claims: Mapping[Path, frozenset[Identity]]


def _is_under(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _failed_scan_root_paths(config: AppConfig, run: PlannedRun) -> list[Path]:
    by_id = {scan_root.scan_root_id: scan_root for scan_root in config.local.scan_roots}
    paths: list[Path] = []
    for scan_root_id in run.scan_root_errors:
        known = run.scan_root_paths.get(scan_root_id)
        if known is not None:
            paths.append(known)
        elif scan_root_id in by_id:
            paths.append(canonical_path(by_id[scan_root_id].path, strict=False))
    return paths


@dataclass(frozen=True)
class _MarkerClassification:
    """What the marker verdict is derived from, captured once from the plan the core runs
    with: each path's identities, where it resolved to, and the roots whose failure leaves a
    path-without-identity unproven. Nothing is re-resolved after the core, so a symlink that
    moves meanwhile cannot change the answer."""

    claims: Mapping[Path, frozenset[Identity]]
    resolved: Mapping[Path, Path | None]
    unproven_roots: tuple[Path, ...]


def index_marker_paths_locked(config: AppConfig, lease: WriterLease, paths: Sequence[Path]) -> MarkerPathsResult:
    """index_paths_locked over marker paths (canonical, absolute), with the per-path verdict
    of C2 computed from the SAME plan and the SAME classification the core ran with (taken once,
    before it), never inferred by the caller. A path with identities is completed iff every
    identity is processed or a confirmed non-document. A path with no identity is completed
    unless it lies under a scan root whose discovery failed or under an ambiguous / git_error
    repo: then nothing proves it belongs to no source. Any unresolved path makes a would-be
    `succeeded` run `partial`."""
    ordered = sorted(set(paths))
    for path in ordered:
        if not path.is_absolute():
            raise ValueError(f"marker path must be absolute, got {path!r}")
    inputs = frozenset(ordered)
    cwd = Path("/")
    captured: list[_MarkerClassification] = []

    def claim_for(run: PlannedRun) -> _Claim:
        resolved = {path: _resolve_target_path(path, cwd) for path in ordered}
        per_path = {path: _claim_resolved_path(run, where) if where is not None else _merge_claims(()) for path, where in resolved.items()}
        captured.append(_MarkerClassification(
            {path: claim.claimed for path, claim in per_path.items()}, resolved,
            (*_failed_scan_root_paths(config, run), *run.blocked_repo_paths),
        ))
        return _merge_claims(per_path.values())

    outcome = _run_index_claim(config, lease, claim_for)
    if outcome.run is None:
        return MarkerPathsResult(outcome.result, frozenset(), inputs, {})

    classification = captured[0]
    finished = outcome.processed | outcome.not_a_document
    unresolved: set[Path] = set()
    for path in ordered:
        identities = classification.claims[path]
        if identities:
            settled = identities <= finished
        else:
            where = classification.resolved[path] or path
            settled = not any(_is_under(where, root) for root in classification.unproven_roots)
        if not settled:
            unresolved.add(path)

    result = outcome.result
    if unresolved and result.outcome == "succeeded":
        result = replace(result, outcome="partial", message=f"{len(unresolved)} marker path(s) could not be resolved")
    return MarkerPathsResult(result, inputs - unresolved, frozenset(unresolved), classification.claims)


def _preflight_existing_index(config: AppConfig) -> RunResult | None:
    """Read-only check BEFORE attempting the writer lock (spec 6.2 point 4): a missing DB,
    or one whose schema or journal mode does not match, is full-sync's job (rebuild),
    never something an incremental run tries to fix. Returns None when the DB is usable."""
    db_path = config.local.db_path
    if not db_path.exists():
        return _deferred_result("no_index")
    try:
        probe = schema.open_reader(db_path)
    except (schema.SchemaMismatchError, schema.JournalModeError) as exc:
        return _deferred_schema_mismatch(db_path, exc)
    probe.close()
    return None


def _index_with_preflight(config: AppConfig, wait_seconds: float, run_locked: Callable[[WriterLease], RunResult]) -> RunResult:
    deferred = _preflight_existing_index(config)
    if deferred is not None:
        return deferred
    try:
        with WriterLock(_writer_lock_path(config), wait_seconds=wait_seconds) as lease:
            return run_locked(lease)
    except WriterLockBusy:
        return _deferred_result("lock_busy", "writer lock busy")


def index_paths(config: AppConfig, paths: Sequence[Path], *, cwd: Path, wait_seconds: float = 0.0) -> RunResult:
    return _index_with_preflight(config, wait_seconds, lambda lease: index_paths_locked(config, lease, paths, cwd=cwd))


def index_identities(config: AppConfig, identities: Sequence[Identity], *, wait_seconds: float = 0.0) -> RunResult:
    return _index_with_preflight(config, wait_seconds, lambda lease: index_identities_locked(config, lease, identities))
