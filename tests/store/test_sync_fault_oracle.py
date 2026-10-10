"""Table-driven fault oracle (spec 8.3). Every row declares the expected RunResult (outcome,
reason_code, clean), whether a new index generation was published, and a data assertion over
the DB before/after the faulty run.

Plan 2b adds the other columns of the spec table: each row is run a second time through the
coordinator (run_writer, the path the CLI and the detached worker take) and also declares what
becomes of the request or marker, how far consecutive_failures moves, and the observed state.
The three "writer killed" rows need a real SIGKILL and live in tests/runtime/test_crash_matrix.py.
"""
from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from agent_context.config.models import (
    AppConfig,
    DiscoveredSource,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    SourceRoot,
    WakeSettings,
)
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.ownership.slug import canonical_path
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.observe import observe
from agent_context.runtime.pending import new_marker, write_marker
from agent_context.runtime.statefiles import StateLayout
from agent_context.runtime.status import read_status
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump


def _approved_policy():
    return SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _superpowers_policy():
    return SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("docs/superpowers/plans/*.md", "docs/superpowers/specs/*.md"), exclude_globs=(),
        status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _config(tmp_path, roots=(), scan_roots=(), discovered_sources=()):
    local = LocalConfig(
        roots=tuple(roots), scan_roots=tuple(scan_roots), discovered_sources=tuple(discovered_sources), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(
        policies={"approved_memory": _approved_policy(), "superpowers_docs": _superpowers_policy()},
        overrides=Overrides(documents={}, claude_slug_aliases={}), local=local,
    )


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


@dataclass(frozen=True)
class _Snapshot:
    dump: dict
    meta: dict


def _snapshot(db_path: Path) -> _Snapshot | None:
    if not db_path.exists():
        return None
    # A plain read-only connection, not schema.open_reader(): the schema-version rows of
    # the table must still be inspectable when the on-disk version is older or newer.
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return _Snapshot(dump=canonical_dump(conn), meta=dict(schema.read_meta(conn)))
    finally:
        conn.close()


@dataclass(frozen=True)
class _Prepared:
    config: AppConfig
    act: Callable[[], sync.RunResult]
    check: Callable[[_Snapshot | None, _Snapshot | None], None]
    request: RunRequest | None = None
    """The same fault, run through the coordinator."""
    markers: tuple[Path, ...] = ()
    """Paths a hook would have left markers for before the coordinator run (manual index)."""


@dataclass(frozen=True)
class _Fault:
    name: str
    prepare: Callable[..., _Prepared]
    outcome: str
    reason_code: str | None
    clean: bool
    published: bool
    """True iff the run must leave a NEW index generation visible to readers: for an
    existing DB, meta.index_generation grew; for a first build, the DB file now exists."""
    request: str
    """What is left of the manual request after the coordinator run: `deleted`, `pending`
    (put back, same operation) or `absent` (the row has no request, e.g. manual index)."""
    full_failures: int
    incremental_failures: int
    observed: tuple[str, str | None]
    """(observed state, reason) of spec 6.7 after the run."""
    writer: tuple[str, str | None] | None = None
    """(outcome, reason_code) of the coordinator when it differs from the sync-level RunResult."""
    marker: str = "none"
    """`restored` when a marker must be back in dirty/ after the run."""


def _approved_root(tmp_path, source_root_id="approved-memory", dirname="approved", required=True):
    return SourceRoot(source_root_id=source_root_id, kind="approved_memory", path=tmp_path / dirname, canonical=True, required=required)


def _repo_config(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    return repo, _config(tmp_path, scan_roots=[scan_root], discovered_sources=discovered)


def _old_schema_db(config):
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    return conn


def _prepare_root_enumeration_failure(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path), _approved_root(tmp_path, "second", "second")])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _write(tmp_path / "second" / "s.md", b"---\nname: s\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    shutil.rmtree(tmp_path / "second")
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")

    def check(before, after):
        paths = {(d["source_root_id"], d["relative_path"]) for d in after.dump["documents"]}
        assert ("second", "s.md") in paths  # the failed root's old data is kept
        assert ("approved-memory", "b.md") in paths  # the healthy root still updates

    return _Prepared(config, lambda: sync.reconcile(config), check, RunRequest("manual_reconcile"))


def _prepare_single_document_parse_failure(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path)])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "a.md", b"\xff\xfe not utf-8")

    def check(before, after):
        assert after.dump["documents"] == []  # the stale good version is removed
        assert [e["relative_path"] for e in after.dump["ingest_errors"]] == ["a.md"]

    return _Prepared(config, lambda: sync.reconcile(config), check, RunRequest("manual_reconcile"))


def _prepare_reconcile_write_transaction_failure(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path)])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nChanged.\n")

    def _boom(conn, doc, *, source_kind, normalizer):
        raise RuntimeError("simulated mid-transaction failure")

    monkeypatch.setattr(sync.writer, "apply_document", _boom)

    def check(before, after):
        assert after.dump == before.dump  # rolled back: the old version is untouched

    return _Prepared(config, lambda: sync.reconcile(config), check, RunRequest("manual_reconcile"))


def _prepare_rebuild_existing_db_not_clean(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path)])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    shutil.rmtree(tmp_path / "approved")

    def check(before, after):
        assert after.dump == before.dump
        assert after.meta == before.meta

    return _Prepared(config, lambda: sync.rebuild(config), check, RunRequest("manual_rebuild"))


def _prepare_first_build_required_root_failure(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path)])

    def check(before, after):
        assert before is None and after is None  # no formal DB file was ever published
        leftovers = [p.name for p in config.local.state_dir.iterdir() if ".build-" in p.name] if config.local.state_dir.exists() else []
        assert leftovers == []

    return _Prepared(config, lambda: sync.rebuild(config), check, RunRequest("manual_rebuild"))


def _prepare_first_build_single_document_error(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path)])
    _write(tmp_path / "approved" / "good.md", b"---\nname: good\n---\nBody.\n")
    _write(tmp_path / "approved" / "bad.md", b"\xff\xfe not utf-8")

    def check(before, after):
        assert before is None
        assert after.meta["last_clean_generation"] == after.meta["index_generation"]
        assert len(after.dump["ingest_errors"]) == 1

    return _Prepared(config, lambda: sync.rebuild(config), check, RunRequest("manual_rebuild"))


def _prepare_index_paths_transaction_failure(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path)])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nChanged.\n")

    def _boom(conn, doc, *, source_kind, normalizer):
        raise RuntimeError("simulated mid-transaction failure")

    monkeypatch.setattr(sync.writer, "apply_document", _boom)

    def check(before, after):
        assert after.dump == before.dump

    return _Prepared(
        config, lambda: sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path), check,
        RunRequest("manual_index"), (canonical_path(tmp_path / "approved" / "a.md", strict=False),),
    )


def _prepare_repo_becomes_git_error(tmp_path, gitutil, monkeypatch):
    repo, config = _repo_config(tmp_path, gitutil)
    assert sync.rebuild(config).outcome == "succeeded"
    (repo / ".git" / "HEAD").write_text("not a valid HEAD\n", encoding="utf-8")

    def check(before, after):
        assert after.dump["documents"] == before.dump["documents"]
        assert {r["source_root_id"] for r in before.dump["source_roots"]} <= {r["source_root_id"] for r in after.dump["source_roots"]}
        assert {r["repo_identity"] for r in before.dump["repos"]} <= {r["repo_identity"] for r in after.dump["repos"]}

    return _Prepared(config, lambda: sync.reconcile(config), check, RunRequest("manual_reconcile"))


def _prepare_repo_vanishes_with_incomplete_discovery(tmp_path, gitutil, monkeypatch):
    repo, clean_config = _repo_config(tmp_path, gitutil)
    assert sync.rebuild(clean_config).outcome == "succeeded"
    broken = ScanRoot(scan_root_id="broken", path=tmp_path / "does-not-exist", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = _config(
        tmp_path, scan_roots=[*clean_config.local.scan_roots, broken],
        discovered_sources=[*clean_config.local.discovered_sources, DiscoveredSource(kind="superpowers_docs", scan_root_id="broken")],
    )
    shutil.rmtree(repo)

    def check(before, after):
        assert after.dump["documents"] == before.dump["documents"]  # PRESERVE
        # The broken scan root adds its own "scan-root-error" source row; every row that
        # existed before must still be there.
        assert all(row in after.dump["source_roots"] for row in before.dump["source_roots"])
        assert after.dump["repos"] == before.dump["repos"]

    return _Prepared(config, lambda: sync.reconcile(config), check, RunRequest("manual_reconcile"))


def _prepare_repo_vanishes_cleanly(tmp_path, gitutil, monkeypatch):
    repo, config = _repo_config(tmp_path, gitutil)
    assert sync.rebuild(config).outcome == "succeeded"
    shutil.rmtree(repo)

    def check(before, after):
        assert before.dump["documents"] != []
        assert after.dump["documents"] == []  # DELETE: documents, source_roots and repos go together
        assert after.dump["source_roots"] == []
        assert after.dump["repos"] == []

    return _Prepared(config, lambda: sync.reconcile(config), check, RunRequest("manual_reconcile"))


def _prepare_older_schema_recovers_through_rebuild(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path)])
    conn = _old_schema_db(config)
    conn.execute("UPDATE meta SET schema_version = 0")
    conn.close()
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    def check(before, after):
        assert after.meta["schema_version"] == schema.SCHEMA_VERSION
        assert [d["relative_path"] for d in after.dump["documents"]] == ["a.md"]

    return _Prepared(config, lambda: sync.rebuild(config), check, RunRequest("manual_rebuild"))


def _prepare_newer_schema_fails_closed(tmp_path, gitutil, monkeypatch):
    config = _config(tmp_path, roots=[_approved_root(tmp_path)])
    conn = _old_schema_db(config)
    conn.execute(f"UPDATE meta SET schema_version = {schema.SCHEMA_VERSION + 1}")
    conn.close()
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    def check(before, after):
        raw = sqlite3.connect(f"{config.local.db_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            assert raw.execute("SELECT schema_version FROM meta").fetchone()[0] == schema.SCHEMA_VERSION + 1
            assert raw.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
        finally:
            raw.close()

    return _Prepared(config, lambda: sync.rebuild(config), check, RunRequest("manual_rebuild"))


_FAULTS = (
    _Fault("root_enumeration_failure_reconcile", _prepare_root_enumeration_failure, "partial", None, False, True,
           "pending", 1, 0, ("failed", "full_sync_failed")),
    _Fault("single_document_parse_failure", _prepare_single_document_parse_failure, "completed_with_errors", None, True, True,
           "deleted", 0, 0, ("clean", None)),
    _Fault("reconcile_write_transaction_failure", _prepare_reconcile_write_transaction_failure, "failed", "transaction_failed", False, False,
           "pending", 1, 0, ("failed", "full_sync_failed")),
    _Fault("rebuild_existing_db_not_clean", _prepare_rebuild_existing_db_not_clean, "failed", "incomplete_run", False, False,
           "pending", 1, 0, ("failed", "full_sync_failed")),
    _Fault("first_build_required_root_failure", _prepare_first_build_required_root_failure, "failed", "incomplete_run", False, False,
           "pending", 1, 0, ("unavailable", "no_index")),
    _Fault("first_build_single_document_error", _prepare_first_build_single_document_error, "completed_with_errors", None, True, True,
           "deleted", 0, 0, ("clean", None)),
    _Fault("index_paths_transaction_failure", _prepare_index_paths_transaction_failure, "failed", "transaction_failed", False, False,
           "absent", 0, 1, ("failed", "incremental_failed"), marker="restored"),
    _Fault("repo_becomes_git_error", _prepare_repo_becomes_git_error, "partial", None, False, False,
           "pending", 1, 0, ("failed", "full_sync_failed")),
    _Fault("repo_vanishes_with_incomplete_discovery", _prepare_repo_vanishes_with_incomplete_discovery, "partial", None, False, False,
           "pending", 1, 0, ("failed", "full_sync_failed")),
    _Fault("repo_vanishes_cleanly", _prepare_repo_vanishes_cleanly, "succeeded", None, True, True,
           "deleted", 0, 0, ("clean", None)),
    _Fault("older_schema_recovers_through_rebuild", _prepare_older_schema_recovers_through_rebuild, "succeeded", None, True, True,
           "deleted", 0, 0, ("clean", None)),
    # The coordinator never runs the core on a newer index (C22): the request stays untouched and
    # the attempt is charged to full_sync once; the outcome is the same failed/schema_newer (C16 R4).
    _Fault("newer_schema_fails_closed", _prepare_newer_schema_fails_closed, "failed", "schema_newer", False, False,
           "pending", 1, 0, ("unavailable", "schema_newer")),
)


@pytest.mark.parametrize("fault", _FAULTS, ids=lambda fault: fault.name)
def test_fault_oracle(fault, tmp_path, gitutil, monkeypatch):
    prepared = fault.prepare(tmp_path, gitutil, monkeypatch)
    before = _snapshot(prepared.config.local.db_path)

    result = prepared.act()
    after = _snapshot(prepared.config.local.db_path)

    assert result.outcome == fault.outcome
    assert result.reason_code == fault.reason_code
    assert result.clean is fault.clean
    if before is None:
        assert (after is not None) is fault.published
    elif after is not None and after.meta["schema_version"] == before.meta["schema_version"]:
        assert (after.meta["index_generation"] > before.meta["index_generation"]) is fault.published
    prepared.check(before, after)


class _Clock:
    def now(self) -> datetime:
        return datetime(2026, 10, 8, tzinfo=timezone.utc)


def _pending_requests(layout: StateLayout) -> list[dict]:
    return [yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted(layout.requests_pending_dir.iterdir())]


@pytest.mark.parametrize("fault", _FAULTS, ids=lambda fault: fault.name)
def test_fault_oracle_through_the_coordinator(fault, tmp_path, gitutil, monkeypatch):
    prepared = fault.prepare(tmp_path, gitutil, monkeypatch)
    config, clock, spawned = prepared.config, _Clock(), []
    layout = StateLayout.for_config(config)
    layout.ensure_dirs()
    for path in prepared.markers:
        write_marker(layout, new_marker(path, reason="test", tool=None, clock=clock))
    before = _snapshot(config.local.db_path)

    result = run_writer(config, prepared.request, spawner=spawned.append, clock=clock)
    after = _snapshot(config.local.db_path)

    assert (result.outcome, result.reason_code) == (fault.writer or (fault.outcome, fault.reason_code))
    status = read_status(layout)
    assert status.full_sync.consecutive_failures == fault.full_failures
    assert status.incremental.consecutive_failures == fault.incremental_failures
    requests = _pending_requests(layout)
    if fault.request == "pending":
        assert [request["operation"] for request in requests] == ["rebuild" if prepared.request.kind == "manual_rebuild" else "reconcile"]
    else:
        assert requests == []
    assert [path.name for path in layout.dirty_dir.iterdir()] != [] if fault.marker == "restored" else not any(layout.dirty_dir.iterdir())
    assert list(layout.processing_dir.iterdir()) == []
    observation = observe(config, layout, clock=clock)
    assert (observation.state, observation.reason) == fault.observed
    if before is None:
        assert (after is not None) is fault.published
    elif after is not None and after.meta["schema_version"] == before.meta["schema_version"]:
        assert (after.meta["index_generation"] > before.meta["index_generation"]) is fault.published
    prepared.check(before, after)
    assert spawned == []
