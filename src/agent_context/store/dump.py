"""canonical_dump(): a deterministic snapshot of the index's logical content (spec 5.6).
Equivalence tests (Task 10, Part B) compare a full rebuild's dump against an incremental
update's dump; they must be byte-for-byte equal regardless of insertion order, which is
why every table here is read in an explicit, stable sort order rather than relying on
SQLite's incidental row order.

`ingest_errors.message` and `documents.ownership_evidence` are NOT normalized here --
writer.apply_document()/apply_failed_document() already normalize them (via
pipeline.persisted_ownership()/PathNormalizer) BEFORE writing (spec 5.6's "寫入 DB 前"),
so this module just reads back whatever is stored.
"""
from __future__ import annotations

import sqlite3
from typing import Any

# Deliberately excludes (spec 5.6): time fields (indexed_at, first_seen, last_seen,
# reconcile timestamps), machine-specific fields (absolute canonical_path, common_dir,
# size, mtime_ns), and per-run fields (index_generation, last_clean_generation, chunk_pk).


def canonical_dump(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    dump: dict[str, list[dict[str, Any]]] = {}

    (schema_version,) = conn.execute("SELECT schema_version FROM meta").fetchone()
    dump["meta"] = [{"schema_version": schema_version}]

    dump["source_roots"] = [
        {"source_root_id": source_root_id, "kind": kind}
        for source_root_id, kind in conn.execute("SELECT source_root_id, kind FROM source_roots ORDER BY source_root_id")
    ]

    # Main checkout's logical identity (spec 5.6): "scan root id + relative path", not
    # the absolute common_dir -- the only machine-independent way to compare two repos
    # discovered on different machines (or the same machine at different times).
    dump["repos"] = [
        {"repo_identity": repo_identity, "status": status, "scan_root_id": scan_root_id, "main_checkout_relative": main_checkout_relative}
        for repo_identity, status, scan_root_id, main_checkout_relative in conn.execute(
            "SELECT repo_identity, status, scan_root_id, main_checkout_relative FROM repos ORDER BY repo_identity"
        )
    ]

    documents_columns = (
        "source_root_id", "relative_path", "source_kind", "content_hash", "ingest_fingerprint",
        "content_group_id", "project_id", "ownership_status", "ownership_evidence", "authority",
        "lifecycle", "scope", "configured_retrieval_policy", "effective_retrieval_policy",
        "metadata_basis", "memory_type", "doc_timestamp", "doc_timestamp_source", "title", "summary",
    )
    dump["documents"] = [
        dict(zip(documents_columns, row))
        for row in conn.execute(f"SELECT {', '.join(documents_columns)} FROM documents ORDER BY source_root_id, relative_path")
    ]

    chunks_columns = ("source_root_id", "relative_path", "ordinal", "heading_path", "text", "start_line", "end_line")
    dump["chunks"] = [
        dict(zip(chunks_columns, row))
        for row in conn.execute(
            f"SELECT {', '.join(chunks_columns)} FROM chunks ORDER BY source_root_id, relative_path, ordinal"
        )
    ]

    policy_columns = ("source_root_id", "relative_path", "rule_id", "reason", "evidence", "before", "after")
    dump["policy_adjustments"] = [
        dict(zip(policy_columns, row))
        for row in conn.execute(
            f"SELECT {', '.join(policy_columns)} FROM policy_adjustments ORDER BY source_root_id, relative_path, rule_id"
        )
    ]

    signal_columns = ("source_root_id", "relative_path", "signal", "value", "rule_version", "evidence", "effect")
    dump["derived_signals"] = [
        dict(zip(signal_columns, row))
        for row in conn.execute(
            f"SELECT {', '.join(signal_columns)} FROM derived_signals "
            "ORDER BY source_root_id, relative_path, signal, rule_version"
        )
    ]

    dump["ingest_errors"] = [
        {
            "source_root_id": source_root_id, "relative_path": relative_path, "error_kind": error_kind,
            "ingest_fingerprint": ingest_fingerprint, "message": message,
        }
        for source_root_id, relative_path, error_kind, message, ingest_fingerprint in conn.execute(
            "SELECT source_root_id, relative_path, error_kind, message, ingest_fingerprint "
            "FROM ingest_errors ORDER BY source_root_id, relative_path"
        )
    ]

    return dump
