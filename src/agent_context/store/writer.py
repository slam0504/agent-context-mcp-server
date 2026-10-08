"""The only module that writes to documents/chunks/policy_adjustments/derived_signals/
ingest_errors/repos/source_roots/meta (spec 4.3 architecture constraint #2). Every
function here assumes the caller already holds a writer connection (schema.open_writer())
and wraps the whole unit of work in transaction() below; no function here commits.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone

from agent_context.adapters.discovery import RepoRecord
from agent_context.pipeline import FailedDocument, IngestedDocument, PathNormalizer, persisted_ownership


@dataclass(frozen=True)
class StoredDocInfo:
    size: int
    mtime_ns: int
    content_hash: str
    ingest_fingerprint: str
    project_id: str | None
    ownership_status: str
    ownership_evidence: str | None


@dataclass(frozen=True)
class StoredErrorInfo:
    """The comparable columns of an ingest_errors row (the time columns are not state)."""
    canonical_path: str | None
    error_kind: str
    message: str
    ingest_fingerprint: str


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """BEGIN IMMEDIATE / COMMIT / ROLLBACK. BEGIN IMMEDIATE (not a bare BEGIN) takes the
    write lock up front, so a concurrent writer connection fails fast at the start of the
    transaction rather than partway through after already doing work -- moot in practice
    given the writer.lock discipline (Task 6, Part B) serializes writers anyway, but keeps
    this module correct standalone."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()


def bump_generation(conn: sqlite3.Connection) -> int:
    new_generation = conn.execute("SELECT index_generation FROM meta").fetchone()[0] + 1
    conn.execute("UPDATE meta SET index_generation = ?", (new_generation,))
    return new_generation


_SETTABLE_META_KEYS = frozenset(
    {
        "index_generation",
        "last_clean_generation",
        "last_reconcile_started_at",
        "last_reconcile_completed_at",
        "last_reconcile_status",
    }
)
"""schema_version and created_at are set exactly once, by schema.create_schema(); they are
deliberately excluded here so set_meta() can never be used to rewrite either."""


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    if key not in _SETTABLE_META_KEYS:
        raise ValueError(f"meta key {key!r} is not settable via set_meta()")
    conn.execute(f"UPDATE meta SET {key} = ?", (value,))  # noqa: S608 -- key is allowlisted above


def _delete_document_dependents(conn: sqlite3.Connection, source_root_id: str, relative_path: str) -> None:
    for table in ("chunks", "policy_adjustments", "derived_signals"):
        conn.execute(f"DELETE FROM {table} WHERE source_root_id = ? AND relative_path = ?", (source_root_id, relative_path))  # noqa: S608


def apply_document(conn: sqlite3.Connection, doc: IngestedDocument, *, source_kind: str, normalizer: PathNormalizer) -> None:
    """Two required keyword-only parameters beyond `doc`:

    `source_kind`: IngestedDocument carries a
    ParsedDocument/ResolvedMetadata/OwnershipResult/fingerprint but no source_kind -- a
    static root's source_root_id (e.g. "approved-memory") does not encode kind at all, so
    there is no way to recover it from `doc` alone, and `documents.source_kind` (spec 5.2)
    is a required column. The caller (rebuild/reconcile/index_paths) already has
    `plan.kind` on hand from the same SourcePlan used to build `doc`.

    `normalizer`: the SAME PathNormalizer (pipeline.path_normalizer()) Part B's
    emits_path_hints recompute gate must use (spec 5.6/6.5) -- project_id/
    ownership_status/ownership_evidence are derived via pipeline.persisted_ownership(doc,
    normalizer), the one shared normalization entry point, so this function never
    maintains its own, independently-drifting serialization rule.

    Removes any prior row for this document_id from every table (including ingest_errors,
    so a document that previously failed and now succeeds does not keep a stale error),
    then inserts the new documents/chunks/policy_adjustments/derived_signals rows.
    """
    file = doc.parsed.file
    now = _now_iso()

    conn.execute("DELETE FROM ingest_errors WHERE source_root_id = ? AND relative_path = ?", (file.source_root_id, file.relative_path))
    conn.execute("DELETE FROM documents WHERE source_root_id = ? AND relative_path = ?", (file.source_root_id, file.relative_path))
    _delete_document_dependents(conn, file.source_root_id, file.relative_path)

    persisted = persisted_ownership(doc, normalizer)

    resolved = doc.resolved
    metadata_basis = json.dumps({field: layer.value for field, layer in resolved.metadata_basis.items()}, sort_keys=True)

    conn.execute(
        """
        INSERT INTO documents (
            source_root_id, relative_path, canonical_path, source_kind, size, mtime_ns,
            content_hash, ingest_fingerprint, content_group_id, project_id,
            ownership_status, ownership_evidence, authority, lifecycle, scope,
            configured_retrieval_policy, effective_retrieval_policy, metadata_basis,
            memory_type, doc_timestamp, doc_timestamp_source, title, summary, indexed_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            file.source_root_id, file.relative_path, str(file.canonical_path), source_kind,
            file.size, file.mtime_ns, doc.parsed.content_hash, doc.ingest_fingerprint,
            # content_group_id (spec 5.1: "完整內容的 hash") is the same raw-bytes hash as
            # content_hash, stored under its own column because the two columns serve
            # different purposes (per-document change detection vs. cross-document
            # content-identical grouping), not because they are computed differently.
            doc.parsed.content_hash,
            persisted.project_id, persisted.ownership_status, persisted.ownership_evidence,
            resolved.authority.value, resolved.lifecycle.value, resolved.scope.value,
            resolved.configured_retrieval_policy.value, resolved.effective_retrieval_policy.value,
            metadata_basis, doc.parsed.memory_type, doc.parsed.doc_timestamp, doc.parsed.doc_timestamp_source,
            doc.parsed.title, doc.parsed.summary, now,
        ),
    )

    for chunk in doc.parsed.chunks:
        conn.execute(
            "INSERT INTO chunks (source_root_id, relative_path, ordinal, heading_path, text, start_line, end_line) "
            "VALUES (?,?,?,?,?,?,?)",
            (
                file.source_root_id, file.relative_path, chunk.ordinal,
                json.dumps(list(chunk.heading_path)), chunk.text, chunk.start_line, chunk.end_line,
            ),
        )

    for adjustment in resolved.policy_adjustments:
        conn.execute(
            "INSERT INTO policy_adjustments (source_root_id, relative_path, rule_id, reason, evidence, before, after) "
            "VALUES (?,?,?,?,?,?,?)",
            (
                file.source_root_id, file.relative_path, adjustment.rule_id, adjustment.reason,
                json.dumps(adjustment.evidence, sort_keys=True), adjustment.before.value, adjustment.after.value,
            ),
        )

    for signal in doc.parsed.signals:
        evidence_json = (
            json.dumps(
                {"start_line": signal.evidence.start_line, "end_line": signal.evidence.end_line, "matched_text": signal.evidence.matched_text}
            )
            if signal.evidence is not None
            else None
        )
        conn.execute(
            "INSERT INTO derived_signals (source_root_id, relative_path, signal, value, rule_version, evidence, effect) "
            "VALUES (?,?,?,?,?,?,?)",
            (file.source_root_id, file.relative_path, signal.signal, signal.value, signal.rule_version, evidence_json, signal.effect),
        )


def _failed_row(failed: FailedDocument, normalizer: PathNormalizer) -> StoredErrorInfo:
    return StoredErrorInfo(
        canonical_path=str(failed.file.canonical_path), error_kind=failed.error.error_kind,
        message=normalizer.normalize(failed.error.message), ingest_fingerprint=failed.ingest_fingerprint,
    )


def failed_document_unchanged(stored: StoredErrorInfo | None, failed: FailedDocument, normalizer: PathNormalizer) -> bool:
    """True when apply_failed_document() would rewrite the stored row to exactly what it
    already holds. It builds the row through the same code path as the write, so the
    comparison cannot drift from what is stored."""
    return stored is not None and stored == _failed_row(failed, normalizer)


def apply_failed_document(conn: sqlite3.Connection, failed: FailedDocument, *, normalizer: PathNormalizer) -> None:
    """Removes any prior documents/chunks/policy_adjustments/derived_signals row for this
    document_id, then upserts ingest_errors -- preserving first_seen across repeated
    failures (the INSERT's own first_seen value is only used the first time; ON CONFLICT's
    UPDATE never touches the column, so an existing first_seen simply survives).

    `normalizer` (required, like apply_document()): `message` is normalized
    via the shared PathNormalizer BEFORE being written (spec 5.6) -- the same entry point
    apply_document() uses for ownership_evidence, so canonical_dump() never has to
    normalize anything itself at read time.
    """
    f = failed.file
    now = _now_iso()
    row = _failed_row(failed, normalizer)

    conn.execute("DELETE FROM documents WHERE source_root_id = ? AND relative_path = ?", (f.source_root_id, f.relative_path))
    _delete_document_dependents(conn, f.source_root_id, f.relative_path)

    conn.execute(
        """
        INSERT INTO ingest_errors (source_root_id, relative_path, canonical_path, error_kind, message, ingest_fingerprint, first_seen, last_seen)
        VALUES (?,?,?,?,?,?,?,?)
        ON CONFLICT (source_root_id, relative_path) DO UPDATE SET
            canonical_path = excluded.canonical_path,
            error_kind = excluded.error_kind,
            message = excluded.message,
            ingest_fingerprint = excluded.ingest_fingerprint,
            last_seen = excluded.last_seen
        """,
        (f.source_root_id, f.relative_path, row.canonical_path, row.error_kind, row.message, row.ingest_fingerprint, now, now),
    )


def delete_document(conn: sqlite3.Connection, source_root_id: str, relative_path: str) -> None:
    conn.execute("DELETE FROM documents WHERE source_root_id = ? AND relative_path = ?", (source_root_id, relative_path))
    _delete_document_dependents(conn, source_root_id, relative_path)
    conn.execute("DELETE FROM ingest_errors WHERE source_root_id = ? AND relative_path = ?", (source_root_id, relative_path))


def delete_source(conn: sqlite3.Connection, source_root_id: str) -> None:
    """Removes every document/chunk/policy_adjustment/derived_signal/ingest_error AND the
    source_roots row itself, in one transaction (the caller's)."""
    for table in ("documents", "chunks", "policy_adjustments", "derived_signals", "ingest_errors"):
        conn.execute(f"DELETE FROM {table} WHERE source_root_id = ?", (source_root_id,))  # noqa: S608
    conn.execute("DELETE FROM source_roots WHERE source_root_id = ?", (source_root_id,))


def upsert_source_root(conn: sqlite3.Connection, source_root_id: str, kind: str, enum_status: str, at: str) -> None:
    conn.execute(
        """
        INSERT INTO source_roots (source_root_id, kind, last_enum_status, last_enum_at)
        VALUES (?,?,?,?)
        ON CONFLICT (source_root_id) DO UPDATE SET
            kind = excluded.kind, last_enum_status = excluded.last_enum_status, last_enum_at = excluded.last_enum_at
        """,
        (source_root_id, kind, enum_status, at),
    )


def update_repos(conn: sqlite3.Connection, repos: Sequence[RepoRecord], *, complete: bool, seen_at: str) -> None:
    """complete=True replaces the whole manifest: every repo_identity NOT in `repos` is
    deleted. complete=False only upserts the observed repos, leaving every other existing
    row untouched. Either way, an existing row's first_seen survives (the ON CONFLICT
    UPDATE never touches that column -- same trick as apply_failed_document's
    ingest_errors upsert); a brand-new row gets first_seen=seen_at.

    The caller decides `complete` using the exact same can_remove_vanished gate Task 8
    uses for delete_source() -- never just discovery_complete alone (see Task 8's own
    docstring for why a repo observed only through an incomplete ownership resolution is
    not safe to treat as "the whole truth" either).
    """
    observed_identities = {repo.repo_identity for repo in repos}
    for repo in repos:
        conn.execute(
            """
            INSERT INTO repos (repo_identity, common_dir, scan_root_id, main_checkout_relative, status, first_seen, last_seen)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT (repo_identity) DO UPDATE SET
                common_dir = excluded.common_dir,
                scan_root_id = excluded.scan_root_id,
                main_checkout_relative = excluded.main_checkout_relative,
                status = excluded.status,
                last_seen = excluded.last_seen
            """,
            (repo.repo_identity, str(repo.common_dir), repo.scan_root_id, repo.main_checkout_relative, repo.status, seen_at, seen_at),
        )
    if complete:
        if observed_identities:
            placeholders = ",".join("?" for _ in observed_identities)
            conn.execute(f"DELETE FROM repos WHERE repo_identity NOT IN ({placeholders})", tuple(observed_identities))  # noqa: S608
        else:
            conn.execute("DELETE FROM repos")


def stored_documents(conn: sqlite3.Connection, source_root_id: str) -> dict[str, StoredDocInfo]:
    rows = conn.execute(
        "SELECT relative_path, size, mtime_ns, content_hash, ingest_fingerprint, "
        "project_id, ownership_status, ownership_evidence FROM documents WHERE source_root_id = ?",
        (source_root_id,),
    ).fetchall()
    return {
        relative_path: StoredDocInfo(
            size=size, mtime_ns=mtime_ns, content_hash=content_hash, ingest_fingerprint=ingest_fingerprint,
            project_id=project_id, ownership_status=ownership_status, ownership_evidence=ownership_evidence,
        )
        for relative_path, size, mtime_ns, content_hash, ingest_fingerprint, project_id, ownership_status, ownership_evidence in rows
    }


def stored_errors(conn: sqlite3.Connection, source_root_id: str) -> dict[str, StoredErrorInfo]:
    """Paths whose last ingest failed. They have no documents row, yet they are still index
    state: it has to go when the file does, and stays untouched while the failure repeats."""
    rows = conn.execute(
        "SELECT relative_path, canonical_path, error_kind, message, ingest_fingerprint FROM ingest_errors WHERE source_root_id = ?",
        (source_root_id,),
    ).fetchall()
    return {
        relative_path: StoredErrorInfo(canonical_path=canonical_path, error_kind=error_kind, message=message, ingest_fingerprint=ingest_fingerprint)
        for relative_path, canonical_path, error_kind, message, ingest_fingerprint in rows
    }


def stored_source_root_ids(conn: sqlite3.Connection) -> frozenset[str]:
    rows = conn.execute("SELECT source_root_id FROM source_roots").fetchall()
    return frozenset(row[0] for row in rows)
