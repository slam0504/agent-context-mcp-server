import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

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
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump
from agent_context.store.lock import InvalidLease, WriterLease


def _approved_policy():
    return SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )



def _codex_policy():
    return SourceKindPolicy(
        source_kind="codex_rollout_summaries", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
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
    policies = {
        "approved_memory": _approved_policy(), "codex_rollout_summaries": _codex_policy(),
        "superpowers_docs": _superpowers_policy(),
    }
    local = LocalConfig(
        roots=tuple(roots), scan_roots=tuple(scan_roots), discovered_sources=tuple(discovered_sources), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(policies=policies, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)


def _one_root_config(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    return _config(tmp_path, roots=[root])


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


_HOLD_LOCK_SCRIPT = """
import sys, time
from pathlib import Path
from agent_context.store.lock import WriterLock

lock_path = Path(sys.argv[1])
hold_seconds = float(sys.argv[2])
with WriterLock(lock_path):
    print("locked", flush=True)
    time.sleep(hold_seconds)
"""



def test_reconcile_defers_when_no_index(tmp_path):
    # Unlike index --paths, reconcile_locked is itself a *_locked core that
    # requires an already-held lease -- the no_index/schema_mismatch check happens AFTER
    # the wrapper takes the writer lock, not instead of taking it (that "skip the lock
    # entirely" shortcut is specific to index --paths' read-only preflight).
    config = _one_root_config(tmp_path)

    result = sync.reconcile(config)

    assert result.outcome == "deferred"
    assert result.reason_code == "no_index"
    assert not config.local.db_path.exists()


def test_reconcile_defers_when_schema_is_older_or_newer(tmp_path):
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    conn.execute("UPDATE meta SET schema_version = 0")
    conn.close()

    result = sync.reconcile(config)

    assert result.outcome == "deferred"
    assert result.reason_code == "schema_mismatch"


def test_reconcile_defers_when_the_stored_schema_version_is_not_a_number(tmp_path):
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    conn.execute("UPDATE meta SET schema_version = 'abc'")
    conn.close()

    result = sync.reconcile(config)

    assert result.outcome == "deferred"
    assert result.reason_code == "schema_mismatch"


_UNUSABLE_INDEX_KINDS = ["arbitrary_bytes", "empty_file", "foreign_sqlite_without_meta", "foreign_wal_sqlite_without_meta"]


def _make_unusable_index(db_path: Path, kind: str) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "arbitrary_bytes":
        db_path.write_bytes(b"this is not an sqlite database\n" * 16)
    elif kind == "empty_file":
        db_path.write_bytes(b"")
    else:
        journal_mode = "WAL" if kind == "foreign_wal_sqlite_without_meta" else "DELETE"
        conn = sqlite3.connect(str(db_path), isolation_level=None)
        conn.execute(f"PRAGMA journal_mode={journal_mode}")
        conn.execute("CREATE TABLE notes (body TEXT)")
        conn.execute("INSERT INTO notes VALUES ('data that belongs to someone else')")
        conn.close()
        # Closing the last connection of a WAL database removes -wal/-shm; a foreign file
        # at rest has no sidecars, so any sidecar a later test sees was created by the code under test.
        assert [p.name for p in db_path.parent.glob(db_path.name + "*")] == [db_path.name]


def _index_files(db_path: Path) -> dict[str, bytes]:
    """Every byte of the index and of its -wal/-shm/-journal companions, so that a reader
    which merely opened the file (and thereby created or rewrote anything) shows up."""
    return {p.name: p.read_bytes() for p in sorted(db_path.parent.glob(db_path.name + "*"))}


def _assert_names_the_file_and_the_manual_removal(message, db_path: Path) -> None:
    assert message is not None
    assert str(db_path) in message
    assert "remove" in message
    assert "rebuild" in message


@pytest.mark.parametrize("kind", _UNUSABLE_INDEX_KINDS)
def test_reconcile_defers_an_unusable_index_file_as_schema_mismatch_and_leaves_it_untouched(tmp_path, kind):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _make_unusable_index(config.local.db_path, kind)
    before = _index_files(config.local.db_path)

    result = sync.reconcile(config)

    assert result.outcome == "deferred"
    assert result.reason_code == "schema_mismatch"
    _assert_names_the_file_and_the_manual_removal(result.message, config.local.db_path)
    assert _index_files(config.local.db_path) == before


def test_reconcile_writes_new_files_and_deletes_vanished(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody one.\n")
    first = sync.rebuild(config)
    assert first.outcome == "succeeded" and first.index_generation == 1

    (tmp_path / "approved" / "a.md").unlink()
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")

    result = sync.reconcile(config)

    assert result.outcome == "succeeded"
    assert result.documents_written == 1
    assert result.documents_deleted == 1
    assert result.index_generation == 3  # one bump for the delete, one for the write
    assert result.clean is True

    conn = schema.open_reader(config.local.db_path)
    try:
        dump = canonical_dump(conn)
    finally:
        conn.close()
    assert {doc["relative_path"] for doc in dump["documents"]} == {"b.md"}


def test_reconcile_second_run_with_no_changes_writes_nothing_and_keeps_generation(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    first = sync.rebuild(config)
    assert first.outcome == "succeeded"

    once = sync.reconcile(config)
    assert once.outcome == "succeeded"
    assert once.documents_written == 0
    assert once.documents_deleted == 0
    assert once.index_generation == 1  # unchanged: no transaction ever bumped it

    twice = sync.reconcile(config)
    assert twice.documents_written == 0
    assert twice.index_generation == 1


def _write_codex_rollout(path: Path, cwd: str, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"thread_id: t1\ncwd: {cwd}\ngit_branch: main\n\n{body}\n", encoding="utf-8")


def test_reconcile_path_hint_kind_is_rewritten_every_run_but_skipped_when_unchanged(tmp_path, monkeypatch):
    root = SourceRoot(source_root_id="codex-rollouts", kind="codex_rollout_summaries", path=tmp_path / "rollouts", canonical=False, required=True)
    config = _config(tmp_path, roots=[root])
    cwd_dir = tmp_path / "some-project"
    cwd_dir.mkdir()
    _write_codex_rollout(tmp_path / "rollouts" / "a.md", str(cwd_dir), "Summary body.")

    first = sync.rebuild(config)
    assert first.outcome == "succeeded"
    assert first.index_generation == 1

    # Nothing on disk changed at all -- the emits_path_hints gate re-ingests "a.md"
    # unconditionally but must find it identical and skip the write.
    second = sync.reconcile(config)
    assert second.outcome == "succeeded"
    assert second.documents_written == 0
    assert second.index_generation == 1

    # The hinted path's identity actually changes (not-a-directory -> a directory is
    # already true above; flip it the other way: directory -> gone) -- now the
    # recomputed ownership evidence/fingerprint differs, so it DOES get rewritten.
    shutil.rmtree(cwd_dir)
    third = sync.reconcile(config)
    assert third.documents_written == 1
    assert third.index_generation == 2


def test_reconcile_partial_when_one_root_fails_preserves_its_documents(tmp_path):
    root_a = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    root_b = SourceRoot(source_root_id="codex-rollouts", kind="codex_rollout_summaries", path=tmp_path / "rollouts", canonical=False, required=True)
    config = _config(tmp_path, roots=[root_a, root_b])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _write_codex_rollout(tmp_path / "rollouts" / "r.md", str(tmp_path / "proj"), "Body.")
    first = sync.rebuild(config)
    assert first.outcome == "succeeded"

    conn = schema.open_reader(config.local.db_path)
    try:
        dump_before = canonical_dump(conn)
    finally:
        conn.close()

    shutil.rmtree(tmp_path / "rollouts")
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")

    result = sync.reconcile(config)

    assert result.outcome == "partial"
    assert result.failed_sources == ("codex-rollouts",)
    assert result.documents_written == 1  # approved-memory's b.md still gets written
    assert result.clean is False

    conn = schema.open_reader(config.local.db_path)
    try:
        dump_after = canonical_dump(conn)
    finally:
        conn.close()
    before_paths = {(d["source_root_id"], d["relative_path"]) for d in dump_before["documents"]}
    after_paths = {(d["source_root_id"], d["relative_path"]) for d in dump_after["documents"]}
    assert before_paths <= after_paths  # nothing from the failed root was removed
    assert ("approved-memory", "b.md") in after_paths


def test_reconcile_unknown_source_filter_is_config_error(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    result = sync.reconcile(config, sources=["does-not-exist"])

    assert result.outcome == "failed"
    assert result.reason_code == "config_error"


def test_reconcile_duplicate_source_root_id_is_identity_collision(tmp_path):
    root_a = SourceRoot(source_root_id="dup", kind="approved_memory", path=tmp_path / "a", canonical=True, required=False)
    root_b = SourceRoot(source_root_id="dup", kind="approved_memory", path=tmp_path / "b", canonical=True, required=False)
    config = _config(tmp_path, roots=[root_a, root_b])
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    conn.close()

    result = sync.reconcile(config)

    assert result.outcome == "failed"
    assert result.reason_code == "identity_collision"


def test_reconcile_transaction_failure_keeps_earlier_commits_but_reports_failed(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    conn = schema.open_reader(config.local.db_path)
    try:
        hashes_before = dict(conn.execute("SELECT relative_path, content_hash FROM documents").fetchall())
    finally:
        conn.close()

    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body one.\n")
    (tmp_path / "approved" / "b.md").write_bytes(b"---\nname: b\n---\nChanged body two.\n")

    real_apply_document = sync.writer.apply_document

    def _flaky(conn, doc, *, source_kind, normalizer):
        if doc.parsed.file.relative_path == "b.md":
            raise RuntimeError("simulated failure on b.md")
        return real_apply_document(conn, doc, source_kind=source_kind, normalizer=normalizer)

    monkeypatch.setattr(sync.writer, "apply_document", _flaky)

    result = sync.reconcile(config)

    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"

    conn = schema.open_reader(config.local.db_path)
    try:
        hashes_after = dict(conn.execute("SELECT relative_path, content_hash FROM documents").fetchall())
    finally:
        conn.close()
    # a.md's own transaction committed before b.md's raised and rolled back -- partial
    # progress from an earlier per-document transaction is never undone by a later one's
    # failure (each document is its own transaction, spec 6.5 point 5).
    assert hashes_after["a.md"] != hashes_before["a.md"]
    assert hashes_after["b.md"] == hashes_before["b.md"]


def _fail_apply_document_for(monkeypatch, suffix):
    real_apply_document = sync.writer.apply_document

    def _flaky(conn, doc, *, source_kind, normalizer):
        if doc.parsed.file.relative_path.endswith(suffix):
            raise RuntimeError(f"simulated failure on {suffix}")
        return real_apply_document(conn, doc, source_kind=source_kind, normalizer=normalizer)

    monkeypatch.setattr(sync.writer, "apply_document", _flaky)


def _new_repo_scan_config(tmp_path, gitutil):
    """An index built before any repo exists under the scan root, then a brand-new repo
    (and therefore a brand-new source) with two plan documents appears."""
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=discovered)
    (tmp_path / "scan").mkdir()
    assert sync.rebuild(config).outcome == "succeeded"

    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "1.md", b"---\nname: one\n---\nBody.\n")
    _write(repo / "docs" / "superpowers" / "plans" / "2.md", b"---\nname: two\n---\nBody.\n")
    return config


def test_reconcile_failure_after_a_new_source_keeps_its_manifest_and_reports_the_commits(tmp_path, gitutil, monkeypatch):
    config = _new_repo_scan_config(tmp_path, gitutil)
    _fail_apply_document_for(monkeypatch, "2.md")

    result = sync.reconcile(config)

    conn = schema.open_reader(config.local.db_path)
    try:
        dump = canonical_dump(conn)
        generation = schema.read_meta(conn)["index_generation"]
    finally:
        conn.close()
    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    # 1.md committed in its own transaction before 2.md failed, so the manifest rows that
    # describe its source and repo must already be there and the result must say so.
    assert [d["relative_path"] for d in dump["documents"]] == ["docs/superpowers/plans/1.md"]
    assert {r["source_root_id"] for r in dump["source_roots"]} == {d["source_root_id"] for d in dump["documents"]}
    assert len(dump["repos"]) == 1
    assert result.documents_written == 1
    assert result.index_generation == generation == 2


@pytest.mark.parametrize(
    ("failing", "committed_documents", "generation"),
    [
        ("update_repos_before_documents", 0, 1),
        ("upsert_source_root", 0, 1),
        ("update_repos_in_final_transaction", 1, 2),
        ("set_meta", 1, 2),
    ],
)
def test_reconcile_maps_a_manifest_or_meta_transaction_failure_to_transaction_failed(
    tmp_path, monkeypatch, failing, committed_documents, generation
):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    conn = schema.open_reader(config.local.db_path)
    try:
        hash_before = conn.execute("SELECT content_hash FROM documents").fetchone()[0]
    finally:
        conn.close()
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")

    real_update_repos = sync.writer.update_repos

    def _update_repos(conn, repos, *, complete, seen_at):
        if failing == "update_repos_before_documents" or (failing == "update_repos_in_final_transaction" and complete):
            raise RuntimeError("manifest-boom")
        return real_update_repos(conn, repos, complete=complete, seen_at=seen_at)

    def _boom(*args, **kwargs):
        raise RuntimeError("manifest-boom")

    monkeypatch.setattr(sync.writer, "update_repos", _update_repos)
    if failing == "upsert_source_root":
        monkeypatch.setattr(sync.writer, "upsert_source_root", _boom)
    if failing == "set_meta":
        monkeypatch.setattr(sync.writer, "set_meta", _boom)

    result = sync.reconcile(config)

    conn = schema.open_reader(config.local.db_path)
    try:
        hash_after = conn.execute("SELECT content_hash FROM documents").fetchone()[0]
        db_generation = schema.read_meta(conn)["index_generation"]
    finally:
        conn.close()
    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    assert result.documents_written == committed_documents
    assert (hash_after != hash_before) == (committed_documents == 1)
    assert result.index_generation == db_generation == generation


def _block_directory(monkeypatch, blocked: Path) -> None:
    """Makes listing `blocked` raise, so slug indexing records an error for it while every
    source root still enumerates normally."""
    import os

    real_scandir = os.scandir

    def _flaky_scandir(path="."):
        if not isinstance(path, int) and Path(os.fsdecode(os.fspath(path))) == blocked:
            raise PermissionError("simulated permission error")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", _flaky_scandir)


def test_reconcile_with_an_unreferenced_broken_scan_root_is_partial_not_succeeded(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    broken = ScanRoot(scan_root_id="broken", path=tmp_path / "does-not-exist", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    broken_config = _config(tmp_path, roots=config.local.roots, scan_roots=[broken])
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")

    result = sync.reconcile(broken_config)

    assert result.outcome == "partial"
    assert result.clean is False
    assert result.failed_sources == ("broken",)
    conn = schema.open_reader(config.local.db_path)
    try:
        paths = {d["relative_path"] for d in canonical_dump(conn)["documents"]}
        status = schema.read_meta(conn)["last_reconcile_status"]
    finally:
        conn.close()
    assert "b.md" in paths  # the documents are still processed
    assert status == "partial"


def test_reconcile_with_a_slug_index_error_is_partial_not_succeeded(tmp_path, monkeypatch):
    (tmp_path / "scan" / "blocked").mkdir(parents=True)
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root], scan_roots=[scan_root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")
    _block_directory(monkeypatch, tmp_path / "scan" / "blocked")

    result = sync.reconcile(config)

    assert result.outcome == "partial"
    assert result.clean is False
    conn = schema.open_reader(config.local.db_path)
    try:
        paths = {d["relative_path"] for d in canonical_dump(conn)["documents"]}
    finally:
        conn.close()
    assert "b.md" in paths


def test_reconcile_full_clean_removes_vanished_repo_source_and_repo_row(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=discovered)

    first = sync.rebuild(config)
    assert first.outcome == "succeeded"
    assert first.documents_written == 1

    conn = schema.open_reader(config.local.db_path)
    try:
        repos_before = canonical_dump(conn)["repos"]
    finally:
        conn.close()
    assert len(repos_before) == 1

    shutil.rmtree(repo)

    result = sync.reconcile(config)

    assert result.outcome == "succeeded"
    assert result.clean is True
    assert result.documents_deleted == 1

    conn = schema.open_reader(config.local.db_path)
    try:
        dump = canonical_dump(conn)
        remaining_source_roots = {row["source_root_id"] for row in dump["source_roots"]}
    finally:
        conn.close()
    assert dump["documents"] == []
    assert dump["repos"] == []
    assert remaining_source_roots == set()


def test_reconcile_partial_scope_never_removes_a_vanished_source(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    static_root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[static_root], scan_roots=[scan_root], discovered_sources=discovered)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    first = sync.rebuild(config)
    assert first.outcome == "succeeded"

    shutil.rmtree(repo)
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")

    result = sync.reconcile(config, sources=["approved-memory"])

    assert result.outcome == "succeeded"
    assert result.clean is False  # partial scope is never "clean" (never updates last_clean_generation)

    conn = schema.open_reader(config.local.db_path)
    try:
        dump = canonical_dump(conn)
    finally:
        conn.close()
    # The vanished repo source's document is untouched: can_remove_vanished requires
    # sources is None, which a partial (--source) reconcile never satisfies.
    repo_docs = [d for d in dump["documents"] if d["relative_path"] == "docs/superpowers/plans/p.md"]
    assert len(repo_docs) == 1


def test_reconcile_incomplete_discovery_never_removes_a_vanished_source(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    good_scan_root = ScanRoot(scan_root_id="good", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    broken_scan_root = ScanRoot(scan_root_id="broken", path=tmp_path / "does-not-exist", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [
        DiscoveredSource(kind="superpowers_docs", scan_root_id="good"),
        DiscoveredSource(kind="superpowers_docs", scan_root_id="broken"),
    ]
    config = _config(tmp_path, scan_roots=[good_scan_root, broken_scan_root], discovered_sources=discovered)

    first = sync.rebuild(config)
    assert first.outcome == "failed"  # rebuild itself refuses: discovery_complete is False

    # Build the DB a different way: create it, then reconcile under the same broken
    # scan root config (discovery_complete False throughout) to prove reconcile also
    # refuses to treat anything as removable while discovery is incomplete.
    config_clean = _config(tmp_path, scan_roots=[good_scan_root], discovered_sources=[DiscoveredSource(kind="superpowers_docs", scan_root_id="good")])
    assert sync.rebuild(config_clean).outcome == "succeeded"
    conn = schema.open_reader(config.local.db_path)
    try:
        dump_before = canonical_dump(conn)
    finally:
        conn.close()

    shutil.rmtree(repo)

    result = sync.reconcile(config)  # now using the config with the broken scan root

    assert result.outcome == "partial"
    assert result.clean is False

    conn = schema.open_reader(config.local.db_path)
    try:
        dump = canonical_dump(conn)
    finally:
        conn.close()
    # Nothing removed: discovery_complete is False for this run, so can_remove_vanished
    # is False even though the repo is gone and the scope is full (sources=None).
    assert dump_before["documents"] != []
    assert dump["documents"] == dump_before["documents"]
    assert dump["repos"] == dump_before["repos"]


def _dump(config) -> dict:
    conn = schema.open_reader(config.local.db_path)
    try:
        return canonical_dump(conn)
    finally:
        conn.close()


def test_reconcile_with_a_failing_listed_root_never_removes_a_static_source_dropped_from_config(tmp_path):
    root_a = SourceRoot(source_root_id="root-a", kind="approved_memory", path=tmp_path / "a", canonical=True, required=True)
    root_b = SourceRoot(source_root_id="root-b", kind="approved_memory", path=tmp_path / "b", canonical=True, required=True)
    _write(tmp_path / "a" / "a.md", b"---\nname: a\n---\nBody.\n")
    _write(tmp_path / "b" / "b.md", b"---\nname: b\n---\nBody.\n")
    assert sync.rebuild(_config(tmp_path, roots=[root_a, root_b])).outcome == "succeeded"
    before = _dump(_config(tmp_path, roots=[root_a, root_b]))

    # root-b leaves the config while root-a, which is still configured, can no longer be
    # listed: without a complete listing nothing proves root-b's documents are gone.
    shutil.rmtree(tmp_path / "a")
    config = _config(tmp_path, roots=[root_a])

    result = sync.reconcile(config)

    assert result.outcome == "partial"
    assert result.failed_sources == ("root-a",)
    assert result.clean is False
    assert result.documents_deleted == 0
    after = _dump(config)
    assert after["documents"] == before["documents"]
    assert {row["source_root_id"] for row in after["source_roots"]} == {"root-a", "root-b"}
    assert after["repos"] == before["repos"]


def test_reconcile_with_a_failing_listed_root_never_removes_a_vanished_repo_or_its_manifest(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    static_root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[static_root], scan_roots=[scan_root], discovered_sources=discovered)
    assert sync.rebuild(config).outcome == "succeeded"
    before = _dump(config)
    assert len(before["repos"]) == 1

    shutil.rmtree(repo)
    shutil.rmtree(tmp_path / "approved")

    result = sync.reconcile(config)

    assert result.outcome == "partial"
    assert result.failed_sources == ("approved-memory",)
    assert result.documents_deleted == 0
    after = _dump(config)
    assert after["documents"] == before["documents"]
    assert {row["source_root_id"] for row in after["source_roots"]} == {row["source_root_id"] for row in before["source_roots"]}
    assert after["repos"] == before["repos"]


def test_reconcile_deletes_the_ingest_error_of_a_file_that_vanished(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _write(tmp_path / "approved" / "bad.md", b"---\nname: bad\n---\nBroken \xff\xfe bytes.\n")
    first = sync.rebuild(config)
    assert first.outcome == "completed_with_errors"
    assert first.index_generation == 1
    assert [(row["relative_path"]) for row in _dump(config)["ingest_errors"]] == ["bad.md"]

    (tmp_path / "approved" / "bad.md").unlink()

    result = sync.reconcile(config)

    assert result.outcome == "succeeded"
    assert result.clean is True
    assert result.documents_deleted == 0  # counts documents rows only; the error row is removed but is not a document
    assert result.index_generation == 2  # dropping the error row changed what the index reports
    dump = _dump(config)
    assert dump["ingest_errors"] == []
    assert [doc["relative_path"] for doc in dump["documents"]] == ["a.md"]

    again = sync.reconcile(config)

    assert again.documents_deleted == 0
    assert again.index_generation == 2


def _config_with_unchanged_failing_file(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _write(tmp_path / "approved" / "bad.md", b"---\nname: bad\n---\nBroken \xff\xfe bytes.\n")
    first = sync.rebuild(config)
    assert first.outcome == "completed_with_errors"
    assert first.index_generation == 1
    return config


def test_reconcile_leaves_an_unchanged_failing_file_alone(tmp_path):
    config = _config_with_unchanged_failing_file(tmp_path)
    before = _dump(config)

    for _ in range(2):
        result = sync.reconcile(config)

        assert result.outcome == "completed_with_errors"  # the failure is still there, so the run still reports it
        assert result.documents_written == 0
        assert result.ingest_errors == 1
        assert result.index_generation == 1
    assert _dump(config) == before


def test_reconcile_writes_a_file_that_stopped_failing(tmp_path):
    config = _config_with_unchanged_failing_file(tmp_path)
    _write(tmp_path / "approved" / "bad.md", b"---\nname: bad\n---\nFixed.\n")

    result = sync.reconcile(config)

    assert result.outcome == "succeeded"
    assert result.documents_written == 1
    assert result.index_generation == 2
    dump = _dump(config)
    assert dump["ingest_errors"] == []
    assert [doc["relative_path"] for doc in dump["documents"]] == ["a.md", "bad.md"]
    assert sync.reconcile(config).index_generation == 2


def test_reconcile_records_a_file_that_started_failing(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).index_generation == 1
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBroken \xff\xfe bytes.\n")

    result = sync.reconcile(config)

    assert result.outcome == "completed_with_errors"
    assert result.ingest_errors == 1
    assert result.index_generation == 2
    dump = _dump(config)
    assert [row["relative_path"] for row in dump["ingest_errors"]] == ["a.md"]
    assert dump["documents"] == []
    assert sync.reconcile(config).index_generation == 2


def test_reconcile_rewrites_a_failure_whose_content_changed(tmp_path):
    config = _config_with_unchanged_failing_file(tmp_path)
    old_message = _dump(config)["ingest_errors"][0]["message"]
    _write(tmp_path / "approved" / "bad.md", b"---\nname: bad\n---\nBroken at another place \xff\xfe bytes.\n")

    result = sync.reconcile(config)

    assert result.outcome == "completed_with_errors"
    assert result.index_generation == 2
    new_message = _dump(config)["ingest_errors"][0]["message"]
    assert new_message != old_message
    assert sync.reconcile(config).index_generation == 2


def _two_root_config(tmp_path):
    root_a = SourceRoot(source_root_id="root-a", kind="approved_memory", path=tmp_path / "a", canonical=True, required=True)
    root_b = SourceRoot(source_root_id="root-b", kind="approved_memory", path=tmp_path / "b", canonical=True, required=True)
    return _config(tmp_path, roots=[root_a, root_b]), _config(tmp_path, roots=[root_a])


def test_reconcile_removing_a_source_without_documents_keeps_the_generation(tmp_path):
    config, config_without_b = _two_root_config(tmp_path)
    _write(tmp_path / "a" / "a.md", b"---\nname: a\n---\nBody.\n")
    (tmp_path / "b").mkdir()
    first = sync.rebuild(config)
    assert first.outcome == "succeeded"
    assert first.index_generation == 1
    assert {row["source_root_id"] for row in _dump(config)["source_roots"]} == {"root-a", "root-b"}

    result = sync.reconcile(config_without_b)

    assert result.outcome == "succeeded"
    assert result.clean is True
    assert result.documents_deleted == 0
    assert result.index_generation == 1
    dump = _dump(config_without_b)
    assert {row["source_root_id"] for row in dump["source_roots"]} == {"root-a"}
    assert len(dump["documents"]) == 1


def test_reconcile_removing_a_source_with_documents_bumps_the_generation(tmp_path):
    config, config_without_b = _two_root_config(tmp_path)
    _write(tmp_path / "a" / "a.md", b"---\nname: a\n---\nBody.\n")
    _write(tmp_path / "b" / "b.md", b"---\nname: b\n---\nBody.\n")
    assert sync.rebuild(config).index_generation == 1

    result = sync.reconcile(config_without_b)

    assert result.outcome == "succeeded"
    assert result.documents_deleted == 1
    assert result.index_generation == 2
    assert {row["source_root_id"] for row in _dump(config_without_b)["source_roots"]} == {"root-a"}


def test_reconcile_removing_a_source_that_holds_only_an_ingest_error_bumps_the_generation(tmp_path):
    config, config_without_b = _two_root_config(tmp_path)
    _write(tmp_path / "a" / "a.md", b"---\nname: a\n---\nBody.\n")
    _write(tmp_path / "b" / "bad.md", b"---\nname: bad\n---\nBroken \xff\xfe bytes.\n")
    first = sync.rebuild(config)
    assert first.outcome == "completed_with_errors"
    assert first.index_generation == 1

    result = sync.reconcile(config_without_b)

    assert result.outcome == "succeeded"
    assert result.documents_deleted == 0  # counts documents rows only; the error row is removed but is not a document
    assert result.index_generation == 2
    dump = _dump(config_without_b)
    assert dump["ingest_errors"] == []
    assert {row["source_root_id"] for row in dump["source_roots"]} == {"root-a"}


def test_reconcile_locked_rejects_forged_lease_and_does_not_write_db(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    forged = object.__new__(WriterLease)
    forged.lock_path = config.local.state_dir / "writer.lock"
    forged._active = True

    with pytest.raises(InvalidLease):
        sync.reconcile_locked(config, forged)

    conn = schema.open_reader(config.local.db_path)
    try:
        meta = schema.read_meta(conn)
    finally:
        conn.close()
    assert meta["index_generation"] == 1


def test_reconcile_wrapper_returns_deferred_lock_busy_when_subprocess_holds_lock(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    lock_path = config.local.state_dir / "writer.lock"
    script_path = lock_path.parent / "_hold_lock.py"
    script_path.write_text(_HOLD_LOCK_SCRIPT, encoding="utf-8")
    repo_src = Path(__file__).resolve().parent.parent.parent / "src"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(repo_src)
    holder = subprocess.Popen(
        [sys.executable, str(script_path), str(lock_path), "1.0"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    try:
        line = holder.stdout.readline()
        assert line.strip() == "locked"

        result = sync.reconcile(config)

        assert result.outcome == "deferred"
        assert result.reason_code == "lock_busy"
    finally:
        holder.wait(timeout=5)
        holder.stdout.close()
        holder.stderr.close()
        assert holder.returncode == 0
