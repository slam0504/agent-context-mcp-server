import dataclasses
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
from agent_context.pipeline import EnumerationResult
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump
from agent_context.store.lock import InvalidLease, WriterLease, WriterLock


def _approved_policy():
    return SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=("drafts/**",), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _superpowers_policy():
    return SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("docs/superpowers/plans/*.md", "docs/superpowers/specs/*.md"), exclude_globs=(),
        status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _codex_policy():
    return SourceKindPolicy(
        source_kind="codex_rollout_summaries", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def _config(tmp_path, roots=(), scan_roots=(), discovered_sources=(), policy_overrides=None):
    policies = {
        "approved_memory": _approved_policy(), "superpowers_docs": _superpowers_policy(),
        "codex_rollout_summaries": _codex_policy(),
    }
    policies.update(policy_overrides or {})
    local = LocalConfig(
        roots=tuple(roots), scan_roots=tuple(scan_roots), discovered_sources=tuple(discovered_sources), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(policies=policies, overrides=Overrides(documents={}, claude_slug_aliases={}), local=local)


def _one_root_config(tmp_path, *, source_root_id="approved-memory", root_dir="approved"):
    root = SourceRoot(source_root_id=source_root_id, kind="approved_memory", path=tmp_path / root_dir, canonical=True, required=True)
    return _config(tmp_path, roots=[root])


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _dump_documents(db_path: Path) -> list[dict]:
    conn = schema.open_reader(db_path)
    try:
        return canonical_dump(conn)["documents"]
    finally:
        conn.close()


def _meta(db_path: Path) -> dict:
    conn = schema.open_reader(db_path)
    try:
        return dict(schema.read_meta(conn))
    finally:
        conn.close()


def test_index_paths_defers_without_lock_when_no_index(tmp_path):
    config = _one_root_config(tmp_path)
    lock_path = config.local.state_dir / "writer.lock"

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)

    assert result.outcome == "deferred"
    assert result.reason_code == "no_index"
    # The read-only preflight never even calls WriterLock -- the lock file is never
    # created by a deferred-before-locking call (spec 6.2 point 4).
    assert not lock_path.exists()


def test_index_paths_defers_without_lock_when_schema_mismatch(tmp_path):
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    conn.execute("UPDATE meta SET schema_version = 0")
    conn.close()
    lock_path = config.local.state_dir / "writer.lock"

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)

    assert result.outcome == "deferred"
    assert result.reason_code == "schema_mismatch"
    assert not lock_path.exists()


def test_index_paths_defers_when_the_stored_schema_version_is_not_a_number(tmp_path):
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    conn.execute("UPDATE meta SET schema_version = 'abc'")
    conn.close()

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)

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


def _incremental_call(entry: str, config, tmp_path):
    if entry == "index_paths":
        return sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)
    return sync.index_identities(config, [("approved-memory", "a.md")])


@pytest.mark.parametrize("entry", ["index_paths", "index_identities"])
@pytest.mark.parametrize("kind", _UNUSABLE_INDEX_KINDS)
def test_incremental_run_defers_an_unusable_index_file_as_schema_mismatch_and_leaves_it_untouched(tmp_path, kind, entry):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _make_unusable_index(config.local.db_path, kind)
    before = _index_files(config.local.db_path)

    result = _incremental_call(entry, config, tmp_path)

    assert result.outcome == "deferred"
    assert result.reason_code == "schema_mismatch"
    _assert_names_the_file_and_the_manual_removal(result.message, config.local.db_path)
    assert _index_files(config.local.db_path) == before
    assert not (config.local.state_dir / "writer.lock").exists()


@pytest.mark.parametrize("entry", ["index_paths", "index_identities"])
def test_incremental_run_defers_a_non_wal_index_that_carries_our_schema_version(tmp_path, entry):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=DELETE")
    schema.create_schema(conn)
    conn.close()
    before = _index_files(config.local.db_path)

    result = _incremental_call(entry, config, tmp_path)

    assert result.outcome == "deferred"
    assert result.reason_code == "schema_mismatch"
    _assert_names_the_file_and_the_manual_removal(result.message, config.local.db_path)
    assert _index_files(config.local.db_path) == before


@pytest.mark.parametrize("kind", _UNUSABLE_INDEX_KINDS)
def test_incremental_locked_entry_points_defer_instead_of_raising_when_the_index_became_unusable(tmp_path, kind):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _make_unusable_index(config.local.db_path, kind)
    before = _index_files(config.local.db_path)

    # The wrapper's preflight ran earlier; the file may have been swapped before the lock.
    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        by_path = sync.index_paths_locked(config, lease, [tmp_path / "approved" / "a.md"], cwd=tmp_path)
        by_identity = sync.index_identities_locked(config, lease, [("approved-memory", "a.md")])

    for result in (by_path, by_identity):
        assert result.outcome == "deferred"
        assert result.reason_code == "schema_mismatch"
        _assert_names_the_file_and_the_manual_removal(result.message, config.local.db_path)
    assert _index_files(config.local.db_path) == before


@pytest.mark.parametrize("kind", _UNUSABLE_INDEX_KINDS)
def test_open_reader_rejects_a_foreign_file_without_creating_or_changing_anything(tmp_path, kind):
    db_path = tmp_path / "state" / "index.db"
    _make_unusable_index(db_path, kind)
    before = _index_files(db_path)

    with pytest.raises(schema.SchemaMismatchError) as excinfo:
        schema.open_reader(db_path)

    assert excinfo.value.found is None
    assert _index_files(db_path) == before


def _open_index_whose_wal_is_ahead_of_its_main_image(db_path: Path) -> sqlite3.Connection:
    """A valid index with every later change left in the WAL: the returned writer connection
    must stay open, because closing the last connection would checkpoint the WAL away."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    writer = sqlite3.connect(str(db_path), isolation_level=None)
    writer.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(writer)
    writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    return writer


def _main_image_meta(db_path: Path, column: str):
    """Reads the database file alone, as an immutable connection does: the WAL is ignored."""
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        return conn.execute(f"SELECT {column} FROM meta").fetchone()[0]
    finally:
        conn.close()


def test_open_reader_returns_a_reader_that_sees_changes_still_in_the_wal(tmp_path):
    db_path = tmp_path / "state" / "index.db"
    writer = _open_index_whose_wal_is_ahead_of_its_main_image(db_path)
    try:
        writer.execute("UPDATE meta SET index_generation = 41")
        assert _main_image_meta(db_path, "index_generation") == 0

        reader = schema.open_reader(db_path)
        try:
            assert schema.read_meta(reader)["index_generation"] == 41
        finally:
            reader.close()
    finally:
        writer.close()


def test_open_reader_judges_the_schema_version_by_the_wal_not_by_the_main_image(tmp_path):
    db_path = tmp_path / "state" / "index.db"
    writer = _open_index_whose_wal_is_ahead_of_its_main_image(db_path)
    try:
        writer.execute("UPDATE meta SET schema_version = ?", (schema.SCHEMA_VERSION + 1,))
        assert _main_image_meta(db_path, "schema_version") == schema.SCHEMA_VERSION

        with pytest.raises(schema.SchemaMismatchError) as excinfo:
            schema.open_reader(db_path)

        assert excinfo.value.found == schema.SCHEMA_VERSION + 1
    finally:
        writer.close()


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


def _spawn_lock_holder(lock_path: Path, hold_seconds: float) -> subprocess.Popen:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    script_path = lock_path.parent / "_hold_lock.py"
    script_path.write_text(_HOLD_LOCK_SCRIPT, encoding="utf-8")
    repo_src = Path(__file__).resolve().parent.parent.parent / "src"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(repo_src)
    proc = subprocess.Popen(
        [sys.executable, str(script_path), str(lock_path), str(hold_seconds)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    line = proc.stdout.readline()
    assert line.strip() == "locked"
    return proc


def _reap(holder: subprocess.Popen) -> None:
    holder.wait(timeout=5)
    holder.stdout.close()
    holder.stderr.close()
    assert holder.returncode == 0


def test_index_paths_preflight_ignores_lock_contention_when_no_index(tmp_path):
    # Task 9's required test: preflight must defer on no_index/schema_mismatch WITHOUT
    # ever attempting the lock -- proven here by holding the lock in a subprocess and
    # confirming the result is still no_index (not lock_busy), and returns immediately.
    config = _one_root_config(tmp_path)
    lock_path = config.local.state_dir / "writer.lock"
    holder = _spawn_lock_holder(lock_path, hold_seconds=2.0)
    try:
        result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)
        assert result.outcome == "deferred"
        assert result.reason_code == "no_index"
    finally:
        _reap(holder)


def test_index_paths_wrapper_returns_lock_busy_when_db_exists_and_subprocess_holds_lock(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    lock_path = config.local.state_dir / "writer.lock"
    holder = _spawn_lock_holder(lock_path, hold_seconds=1.0)
    try:
        result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)
        assert result.outcome == "deferred"
        assert result.reason_code == "lock_busy"
    finally:
        _reap(holder)


def test_index_paths_writes_a_new_file_updates_an_existing_one_and_deletes_a_vanished_one(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody one.\n")
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    meta_after_rebuild = _meta(config.local.db_path)

    # New file.
    _write(tmp_path / "approved" / "c.md", b"---\nname: c\n---\nBody three.\n")
    result_new = sync.index_paths(config, [tmp_path / "approved" / "c.md"], cwd=tmp_path)
    assert result_new.outcome == "succeeded"
    assert result_new.documents_written == 1
    assert result_new.processed == (("approved-memory", "c.md"),)
    assert {d["relative_path"] for d in _dump_documents(config.local.db_path)} == {"a.md", "b.md", "c.md"}

    # Updated file.
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")
    result_update = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)
    assert result_update.outcome == "succeeded"
    assert result_update.documents_written == 1
    assert result_update.processed == (("approved-memory", "a.md"),)

    # Vanished file: deleted because its root (approved-memory) enumerates cleanly.
    (tmp_path / "approved" / "b.md").unlink()
    result_delete = sync.index_paths(config, [tmp_path / "approved" / "b.md"], cwd=tmp_path)
    assert result_delete.outcome == "succeeded"
    assert result_delete.documents_deleted == 1
    assert result_delete.processed == (("approved-memory", "b.md"),)
    assert {d["relative_path"] for d in _dump_documents(config.local.db_path)} == {"a.md", "c.md"}

    # index --paths never touches last_reconcile_*/last_clean_generation: all three
    # index_paths calls above must leave them exactly as the initial rebuild left them.
    meta = _meta(config.local.db_path)
    assert meta["last_reconcile_started_at"] == meta_after_rebuild["last_reconcile_started_at"]
    assert meta["last_reconcile_completed_at"] == meta_after_rebuild["last_reconcile_completed_at"]
    assert meta["last_clean_generation"] == meta_after_rebuild["last_clean_generation"] == 1


def test_index_paths_missing_parent_directory_is_fail_closed_not_a_crash(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    # The whole subdirectory the path would have lived under was removed.
    result = sync.index_paths(config, [tmp_path / "approved" / "gone-dir" / "gone.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 0
    assert result.documents_deleted == 0
    assert result.processed == (("approved-memory", "gone-dir/gone.md"),)  # nothing stored, nothing to do


def test_index_paths_resolves_through_a_symlinked_ancestor(tmp_path):
    # The configured root itself stays a real directory (Part A's secure dir-fd walker
    # opens the root with O_NOFOLLOW and rejects a symlinked root outright -- unrelated
    # to Task 9). What Task 9 must get right is resolving a HOOK-supplied path that
    # addresses the same file through a DIFFERENT, symlinked ancestor.
    real_root = tmp_path / "approved"
    real_root.mkdir()
    _write(real_root / "a.md", b"---\nname: a\n---\nBody.\n")
    alias = tmp_path / "alias-to-approved"
    alias.symlink_to(real_root, target_is_directory=True)

    config = _one_root_config(tmp_path)
    assert sync.rebuild(config).outcome == "succeeded"

    _write(real_root / "b.md", b"---\nname: b\n---\nBody two.\n")
    # Address the new file THROUGH the symlinked alias -- canonical resolution must
    # still land it inside the real, configured root.
    result = sync.index_paths(config, [alias / "b.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 1
    assert {d["relative_path"] for d in _dump_documents(config.local.db_path)} == {"a.md", "b.md"}


def test_index_paths_writes_a_document_once_when_the_same_path_is_given_twice(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).index_generation == 1
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md", tmp_path / "approved" / "a.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 1
    assert result.index_generation == 2


def test_index_paths_writes_a_document_once_when_a_symlink_spelling_names_the_same_file(tmp_path):
    real_root = tmp_path / "approved"
    _write(real_root / "a.md", b"---\nname: a\n---\nBody.\n")
    alias = tmp_path / "alias-to-approved"
    alias.symlink_to(real_root, target_is_directory=True)
    config = _one_root_config(tmp_path)
    assert sync.rebuild(config).index_generation == 1
    (real_root / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")

    result = sync.index_paths(config, [real_root / "a.md", alias / "a.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 1
    assert result.index_generation == 2


def test_index_paths_deletes_a_vanished_document_once_when_the_same_path_is_given_twice(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).index_generation == 1
    (tmp_path / "approved" / "a.md").unlink()

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md", tmp_path / "approved" / "a.md"], cwd=tmp_path)

    assert result.documents_deleted == 1
    assert result.index_generation == 2


def test_index_paths_path_outside_any_root_is_a_no_op(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    outside = tmp_path / "elsewhere" / "x.md"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_bytes(b"---\nname: x\n---\nBody.\n")

    result = sync.index_paths(config, [outside], cwd=tmp_path)

    # spec 6.2 point 2: the hook ends with exit 0 for a path outside every root before any
    # marker exists, so there is no claimed identity that could be left unprocessed.
    assert result.outcome == "succeeded"
    assert result.documents_written == 0
    assert result.documents_deleted == 0
    assert result.processed == ()
    assert result.failed_sources == ()
    assert result.message is None
    assert result.index_generation == 1


def test_index_paths_exclude_glob_hit_is_a_no_op_outside_the_whitelist(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    excluding = dataclasses.replace(_recursive_approved_policy(), exclude_globs=("drafts/**",))
    config = _config(tmp_path, roots=[root], policy_overrides={"approved_memory": excluding})
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    excluded = tmp_path / "approved" / "drafts" / "wip.md"
    _write(excluded, b"---\nname: wip\n---\nBody.\n")

    result = sync.index_paths(config, [excluded], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 0
    assert result.processed == ()
    assert result.failed_sources == ()
    assert {d["relative_path"] for d in _dump_documents(config.local.db_path)} == {"a.md"}
    assert result.index_generation == 1


def test_index_paths_include_mismatch_is_a_no_op_outside_the_whitelist(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    not_markdown = tmp_path / "approved" / "notes.txt"
    _write(not_markdown, b"plain text\n")

    result = sync.index_paths(config, [not_markdown], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 0
    assert result.processed == ()
    assert {d["relative_path"] for d in _dump_documents(config.local.db_path)} == {"a.md"}
    assert result.index_generation == 1


def test_index_paths_removes_a_stale_row_when_the_path_is_now_excluded(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    including_drafts = _config(tmp_path, roots=[root], policy_overrides={"approved_memory": _recursive_approved_policy()})
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _write(tmp_path / "approved" / "drafts" / "wip.md", b"---\nname: wip\n---\nBody.\n")
    assert sync.rebuild(including_drafts).outcome == "succeeded"
    excluding = dataclasses.replace(_recursive_approved_policy(), exclude_globs=("drafts/**",))
    config = _config(tmp_path, roots=[root], policy_overrides={"approved_memory": excluding})

    result = sync.index_paths(config, [tmp_path / "approved" / "drafts" / "wip.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_deleted == 1
    assert result.processed == (("approved-memory", "drafts/wip.md"),)
    assert {d["relative_path"] for d in _dump_documents(config.local.db_path)} == {"a.md"}


def test_index_paths_same_path_hits_two_equal_static_roots(tmp_path):
    shared_dir = tmp_path / "shared"
    root_a = SourceRoot(source_root_id="root-a", kind="approved_memory", path=shared_dir, canonical=True, required=True)
    root_b = SourceRoot(source_root_id="root-b", kind="approved_memory", path=shared_dir, canonical=True, required=True)
    config = _config(tmp_path, roots=[root_a, root_b])
    _write(shared_dir / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    _write(shared_dir / "b.md", b"---\nname: b\n---\nBody two.\n")
    result = sync.index_paths(config, [shared_dir / "b.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 2  # one per matching SourcePlan
    assert result.processed == (("root-a", "b.md"), ("root-b", "b.md"))

    conn = schema.open_reader(config.local.db_path)
    try:
        rows = conn.execute("SELECT source_root_id, relative_path FROM documents WHERE relative_path = 'b.md'").fetchall()
    finally:
        conn.close()
    assert set(rows) == {("root-a", "b.md"), ("root-b", "b.md")}


def _recursive_approved_policy():
    return SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("**/*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )


def test_index_paths_same_path_hits_a_nested_root_pair(tmp_path):
    outer_dir = tmp_path / "outer"
    inner_dir = outer_dir / "inner"
    outer_root = SourceRoot(source_root_id="outer", kind="approved_memory", path=outer_dir, canonical=True, required=True)
    inner_root = SourceRoot(source_root_id="inner", kind="approved_memory", path=inner_dir, canonical=True, required=True)
    config = _config(tmp_path, roots=[outer_root, inner_root], policy_overrides={"approved_memory": _recursive_approved_policy()})
    _write(outer_dir / "top.md", b"---\nname: top\n---\nBody.\n")
    _write(inner_dir / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    _write(inner_dir / "b.md", b"---\nname: b\n---\nBody two.\n")
    result = sync.index_paths(config, [inner_dir / "b.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    # "inner/b.md" is inside BOTH roots (outer's relative path is "inner/b.md",
    # inner's relative path is "b.md") -- both must get their own document row.
    assert result.documents_written == 2
    assert result.processed == (("inner", "b.md"), ("outer", "inner/b.md"))

    conn = schema.open_reader(config.local.db_path)
    try:
        rows = conn.execute("SELECT source_root_id, relative_path FROM documents ORDER BY source_root_id").fetchall()
    finally:
        conn.close()
    assert ("inner", "b.md") in rows
    assert ("outer", "inner/b.md") in rows


def test_index_paths_same_path_hits_a_static_root_overlapping_a_discovered_repo(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    # approved_memory (a plain static-root kind, unlike superpowers_docs which asserts
    # ctx.repo is not None) configured to recursively cover the SAME directory a repo is
    # ALSO discovered under -- a path inside it is claimed by both SourcePlans at once.
    static_root = SourceRoot(source_root_id="static-over-repo", kind="approved_memory", path=repo, canonical=False, required=True)
    config = _config(
        tmp_path, roots=[static_root], scan_roots=[scan_root], discovered_sources=discovered,
        policy_overrides={"approved_memory": _recursive_approved_policy()},
    )

    first = sync.rebuild(config)
    assert first.outcome == "succeeded"
    assert first.documents_written == 2  # once via the static root, once via the discovered repo

    _write(repo / "docs" / "superpowers" / "specs" / "s.md", b"---\nname: s\n---\nBody.\n")
    result = sync.index_paths(config, [repo / "docs" / "superpowers" / "specs" / "s.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 2

    conn = schema.open_reader(config.local.db_path)
    try:
        rows = conn.execute(
            "SELECT source_root_id, relative_path FROM documents WHERE relative_path = 'docs/superpowers/specs/s.md'"
        ).fetchall()
    finally:
        conn.close()
    assert len(rows) == 2
    assert {r[0] for r in rows} == {"static-over-repo"} | {sid for sid, _ in rows if sid != "static-over-repo"}
    # One row is the static root; the other is whatever repo_source_root_id() the
    # discovery layer assigned -- just confirm it is NOT the static root's own id twice.
    assert len({r[0] for r in rows}) == 2


def test_index_paths_ignores_a_path_under_a_git_error_repo_and_processes_the_others(tmp_path, gitutil, monkeypatch):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    static_root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[static_root], scan_roots=[scan_root], discovered_sources=discovered)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    # Corrupt the repo's HEAD so git itself refuses to recognize it -> discovery
    # classifies it "git_error", which plan_run() turns into a SourcePlan.planned_error.
    (repo / ".git" / "HEAD").write_text("not a valid HEAD\n", encoding="utf-8")

    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")
    result = sync.index_paths(
        config,
        [repo / "docs" / "superpowers" / "plans" / "new.md", tmp_path / "approved" / "b.md"],
        cwd=tmp_path,
    )

    # A git_error repo plan has no root path, so the repo's file maps to no identity of this
    # plan and the raw path layer ignores it (spec 6.2 point 2); the other target is processed.
    assert result.outcome == "succeeded"
    assert result.processed == (("approved-memory", "b.md"),)
    assert result.documents_written == 1  # only approved-memory's b.md
    assert "b.md" in {d["relative_path"] for d in _dump_documents(config.local.db_path)}
    assert "docs/superpowers/plans/new.md" not in {d["relative_path"] for d in _dump_documents(config.local.db_path)}


def test_index_paths_failure_after_a_new_source_keeps_its_manifest_and_reports_the_commits(tmp_path, gitutil, monkeypatch):
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    config = _config(tmp_path, scan_roots=[scan_root], discovered_sources=discovered)
    (tmp_path / "scan").mkdir()
    assert sync.rebuild(config).outcome == "succeeded"
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    plans = repo / "docs" / "superpowers" / "plans"
    _write(plans / "1.md", b"---\nname: one\n---\nBody.\n")
    _write(plans / "2.md", b"---\nname: two\n---\nBody.\n")

    real_apply_document = sync.writer.apply_document

    def _flaky(conn, doc, *, source_kind, normalizer):
        if doc.parsed.file.relative_path.endswith("2.md"):
            raise RuntimeError("simulated failure on 2.md")
        return real_apply_document(conn, doc, source_kind=source_kind, normalizer=normalizer)

    monkeypatch.setattr(sync.writer, "apply_document", _flaky)

    result = sync.index_paths(config, [plans / "1.md", plans / "2.md"], cwd=tmp_path)

    conn = schema.open_reader(config.local.db_path)
    try:
        dump = canonical_dump(conn)
        generation = schema.read_meta(conn)["index_generation"]
    finally:
        conn.close()
    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    assert [d["relative_path"] for d in dump["documents"]] == ["docs/superpowers/plans/1.md"]
    assert {r["source_root_id"] for r in dump["source_roots"]} == {d["source_root_id"] for d in dump["documents"]}
    assert len(dump["repos"]) == 1
    assert result.documents_written == 1
    assert result.index_generation == generation == 2
    assert result.processed == ()


@pytest.mark.parametrize("failing", ["update_repos", "upsert_source_root"])
def test_index_paths_maps_a_manifest_transaction_failure_to_transaction_failed(tmp_path, monkeypatch, failing):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    hash_before = _dump_documents(config.local.db_path)[0]["content_hash"]
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")

    def _boom(*args, **kwargs):
        raise RuntimeError("manifest-boom")

    monkeypatch.setattr(sync.writer, failing, _boom)

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)

    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    assert result.documents_written == 0
    assert result.processed == ()
    assert _dump_documents(config.local.db_path)[0]["content_hash"] == hash_before
    assert result.index_generation == _meta(config.local.db_path)["index_generation"] == 1


def test_index_paths_ignores_an_unreferenced_broken_scan_root_when_every_target_is_processed(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    broken = ScanRoot(scan_root_id="broken", path=tmp_path / "does-not-exist", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    broken_config = _config(tmp_path, roots=config.local.roots, scan_roots=[broken])
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")

    result = sync.index_paths(broken_config, [tmp_path / "approved" / "b.md"], cwd=tmp_path)

    # Discovery is incomplete, but not for this target: that is reconcile's job to report.
    assert result.outcome == "succeeded"
    assert result.clean is False
    assert result.failed_sources == ()
    assert result.processed == (("approved-memory", "b.md"),)
    assert result.documents_written == 1
    assert "b.md" in {d["relative_path"] for d in _dump_documents(config.local.db_path)}


def test_index_paths_ignores_a_slug_index_error_when_every_target_is_processed(tmp_path, monkeypatch):
    (tmp_path / "scan" / "blocked").mkdir(parents=True)
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    config = _config(tmp_path, roots=[root], scan_roots=[scan_root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")
    real_iterdir = Path.iterdir

    def _flaky_iterdir(self):
        if self == tmp_path / "scan" / "blocked":
            raise PermissionError("simulated permission error")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _flaky_iterdir)

    result = sync.index_paths(config, [tmp_path / "approved" / "b.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.clean is False
    assert result.processed == (("approved-memory", "b.md"),)
    assert "b.md" in {d["relative_path"] for d in _dump_documents(config.local.db_path)}


def _codex_rollout_config(tmp_path):
    root = SourceRoot(source_root_id="codex-rollouts", kind="codex_rollout_summaries", path=tmp_path / "rollouts", canonical=False, required=True)
    return _config(tmp_path, roots=[root])


def test_index_paths_lists_an_unchanged_path_hint_document_as_processed_without_writing(tmp_path):
    config = _codex_rollout_config(tmp_path)
    cwd_dir = tmp_path / "some-project"
    cwd_dir.mkdir()
    _write(tmp_path / "rollouts" / "a.md", f"thread_id: t1\ncwd: {cwd_dir}\ngit_branch: main\n\nSummary.\n".encode())
    assert sync.rebuild(config).index_generation == 1

    result = sync.index_paths(config, [tmp_path / "rollouts" / "a.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 0
    assert result.index_generation == 1
    assert result.processed == (("codex-rollouts", "a.md"),)


def test_index_paths_counts_a_document_that_became_invalid_utf8_as_processed(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nBroken \xff\xfe bytes.\n")

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)

    # The error is recorded in ingest_errors, so the target is done: not completed_with_errors.
    assert result.outcome == "succeeded"
    assert result.ingest_errors == 1
    assert result.documents_written == 0
    assert result.processed == (("approved-memory", "a.md"),)
    conn = schema.open_reader(config.local.db_path)
    try:
        rows = conn.execute("SELECT source_root_id, relative_path, error_kind FROM ingest_errors").fetchall()
    finally:
        conn.close()
    assert rows == [("approved-memory", "a.md", "utf8_decode")]


def _config_with_one_ingest_error(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _write(tmp_path / "approved" / "bad.md", b"---\nname: bad\n---\nBroken \xff\xfe bytes.\n")
    first = sync.rebuild(config)
    assert first.outcome == "completed_with_errors"
    assert first.index_generation == 1
    return config


def _ingest_error_paths(db_path: Path) -> list[str]:
    conn = schema.open_reader(db_path)
    try:
        return [row["relative_path"] for row in canonical_dump(conn)["ingest_errors"]]
    finally:
        conn.close()


def test_index_paths_deletes_the_ingest_error_of_a_file_that_vanished(tmp_path):
    config = _config_with_one_ingest_error(tmp_path)
    assert _ingest_error_paths(config.local.db_path) == ["bad.md"]
    (tmp_path / "approved" / "bad.md").unlink()

    result = sync.index_paths(config, [tmp_path / "approved" / "bad.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_deleted == 0  # counts documents rows only; the error row is removed but is not a document
    assert result.index_generation == 2
    assert result.processed == (("approved-memory", "bad.md"),)
    assert _ingest_error_paths(config.local.db_path) == []
    assert [doc["relative_path"] for doc in _dump_documents(config.local.db_path)] == ["a.md"]


def test_index_paths_leaves_a_target_unprocessed_when_its_source_cannot_be_listed(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    shutil.rmtree(tmp_path / "approved")

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)

    assert result.outcome == "partial"
    assert result.failed_sources == ("approved-memory",)
    assert result.processed == ()
    assert result.documents_deleted == 0
    assert {d["relative_path"] for d in _dump_documents(config.local.db_path)} == {"a.md"}


def test_index_paths_reports_a_source_with_a_planned_error_as_unprocessed(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    hash_before = _dump_documents(config.local.db_path)[0]["content_hash"]
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")
    real_plan_run = sync.plan_run

    def _plan_run_with_a_planned_error(cfg):
        run = real_plan_run(cfg)
        sources = tuple(dataclasses.replace(plan, planned_error="simulated planned_error") for plan in run.sources)
        return dataclasses.replace(run, sources=sources)

    monkeypatch.setattr(sync, "plan_run", _plan_run_with_a_planned_error)

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md"], cwd=tmp_path)

    assert result.outcome == "partial"
    assert result.failed_sources == ("approved-memory",)
    assert result.processed == ()
    assert result.documents_written == 0
    assert _dump_documents(config.local.db_path)[0]["content_hash"] == hash_before


def test_index_paths_separates_overlapping_sources_by_identity_when_one_cannot_be_listed(tmp_path, monkeypatch):
    shared_dir = tmp_path / "shared"
    root_a = SourceRoot(source_root_id="root-a", kind="approved_memory", path=shared_dir, canonical=True, required=True)
    root_b = SourceRoot(source_root_id="root-b", kind="approved_memory", path=shared_dir, canonical=True, required=True)
    config = _config(tmp_path, roots=[root_a, root_b])
    _write(shared_dir / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(shared_dir / "b.md", b"---\nname: b\n---\nBody two.\n")
    real_enumerate = sync.enumerate_source

    def _enumerate(plan):
        if plan.source_root_id == "root-b":
            return EnumerationResult(files=(), error="simulated listing failure", optional_missing=False)
        return real_enumerate(plan)

    monkeypatch.setattr(sync, "enumerate_source", _enumerate)

    result = sync.index_paths(config, [shared_dir / "b.md"], cwd=tmp_path)

    assert result.outcome == "partial"
    assert result.processed == (("root-a", "b.md"),)
    assert result.failed_sources == ("root-b",)
    assert result.documents_written == 1
    conn = schema.open_reader(config.local.db_path)
    try:
        rows = conn.execute("SELECT source_root_id FROM documents WHERE relative_path = 'b.md'").fetchall()
    finally:
        conn.close()
    assert rows == [("root-a",)]


def test_index_paths_treats_an_unresolvable_path_as_a_no_op_and_still_processes_the_others(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    (tmp_path / "approved" / "locked").mkdir()
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")
    real_canonical = sync.canonical_path

    def _canonical(path, *, strict=False):
        if strict and Path(path).name == "locked":
            raise OSError("simulated: ancestor cannot be resolved")
        return real_canonical(path, strict=strict)

    monkeypatch.setattr(sync, "canonical_path", _canonical)

    result = sync.index_paths(config, [tmp_path / "approved" / "locked" / "x.md", tmp_path / "approved" / "b.md"], cwd=tmp_path)

    # An unresolvable path never maps to an identity, so nothing was claimed for it.
    assert result.outcome == "succeeded"
    assert result.processed == (("approved-memory", "b.md"),)
    assert result.failed_sources == ()


def test_index_paths_failure_after_a_partial_commit_reports_no_processed_identity(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")
    real_apply_document = sync.writer.apply_document

    def _flaky(conn, doc, *, source_kind, normalizer):
        if doc.parsed.file.relative_path == "b.md":
            raise RuntimeError("simulated failure on b.md")
        return real_apply_document(conn, doc, source_kind=source_kind, normalizer=normalizer)

    monkeypatch.setattr(sync.writer, "apply_document", _flaky)

    result = sync.index_paths(config, [tmp_path / "approved" / "a.md", tmp_path / "approved" / "b.md"], cwd=tmp_path)

    # a.md really was committed, yet nothing is reported as processed: the caller puts every
    # claimed marker back, and re-running is safe.
    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    assert result.documents_written == 1
    assert result.processed == ()


def test_index_paths_rejects_forged_lease_and_does_not_write_db(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    forged = object.__new__(WriterLease)
    forged.lock_path = config.local.state_dir / "writer.lock"
    forged._active = True

    with pytest.raises(InvalidLease):
        sync.index_paths_locked(config, forged, [tmp_path / "approved" / "a.md"], cwd=tmp_path)

    assert _meta(config.local.db_path)["index_generation"] == 1


def _static_over_repo_config(tmp_path, gitutil):
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    _write(repo / "docs" / "superpowers" / "plans" / "p.md", b"---\nname: p\n---\nBody.\n")
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    discovered = [DiscoveredSource(kind="superpowers_docs", scan_root_id="scan")]
    static_root = SourceRoot(source_root_id="static-over-repo", kind="approved_memory", path=repo, canonical=False, required=True)
    config = _config(
        tmp_path, roots=[static_root], scan_roots=[scan_root], discovered_sources=discovered,
        policy_overrides={"approved_memory": _recursive_approved_policy()},
    )
    return config, repo


def _repo_source_root_id(db_path: Path) -> str:
    conn = schema.open_reader(db_path)
    try:
        (source_root_id,) = conn.execute("SELECT source_root_id FROM source_roots WHERE source_root_id != 'static-over-repo'").fetchone()
    finally:
        conn.close()
    return source_root_id


def test_index_identities_keeps_a_claimed_repo_identity_unprocessed_while_the_static_root_covers_the_same_file(tmp_path, gitutil):
    config, repo = _static_over_repo_config(tmp_path, gitutil)
    assert sync.rebuild(config).outcome == "succeeded"
    repo_id = _repo_source_root_id(config.local.db_path)
    relative = "docs/superpowers/plans/p.md"
    # Break the repo after the normal rebuild: its plan becomes a planned_error without a
    # root_path, yet the static root still lists the very same file.
    (repo / ".git" / "HEAD").write_text("not a valid HEAD\n", encoding="utf-8")
    (repo / relative).write_bytes(b"---\nname: p\n---\nChanged body.\n")

    result = sync.index_identities(config, [("static-over-repo", relative), (repo_id, relative)])

    assert result.outcome == "partial"
    assert result.processed == (("static-over-repo", relative),)
    assert result.failed_sources == (repo_id,)
    assert result.documents_written == 1
    assert (repo_id, relative) in {(d["source_root_id"], d["relative_path"]) for d in _dump_documents(config.local.db_path)}


def test_index_paths_lets_the_static_root_handle_a_path_whose_overlapping_repo_is_broken(tmp_path, gitutil):
    config, repo = _static_over_repo_config(tmp_path, gitutil)
    assert sync.rebuild(config).outcome == "succeeded"
    relative = "docs/superpowers/plans/p.md"
    (repo / ".git" / "HEAD").write_text("not a valid HEAD\n", encoding="utf-8")
    (repo / relative).write_bytes(b"---\nname: p\n---\nChanged body.\n")

    result = sync.index_paths(config, [repo / relative], cwd=tmp_path)

    # The raw path layer only claims identities the current plan can name (spec 6.2 point
    # 2); the broken repo no longer names one, so this is a clean run for the static root.
    # Whoever claimed the repo's identity must use index_identities to see it stay open.
    assert result.outcome == "succeeded"
    assert result.processed == (("static-over-repo", relative),)
    assert result.failed_sources == ()


def test_index_identities_reports_noop_delete_write_and_ingest_error_as_processed(tmp_path):
    config = _one_root_config(tmp_path)
    for name in ("a", "b", "c"):
        _write(tmp_path / "approved" / f"{name}.md", f"---\nname: {name}\n---\nBody.\n".encode())
    assert sync.rebuild(config).outcome == "succeeded"
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")
    (tmp_path / "approved" / "b.md").unlink()
    (tmp_path / "approved" / "c.md").write_bytes(b"---\nname: c\n---\nBroken \xff\xfe bytes.\n")
    claimed = [("approved-memory", name) for name in ("a.md", "b.md", "c.md", "never-existed.md")]

    result = sync.index_identities(config, claimed)

    assert result.outcome == "succeeded"
    assert result.documents_written == 1
    assert result.documents_deleted == 1
    assert result.ingest_errors == 1
    assert result.processed == tuple(claimed)
    assert result.failed_sources == ()
    assert result.clean is False


def test_index_paths_leaves_an_unchanged_failing_file_alone(tmp_path):
    config = _config_with_one_ingest_error(tmp_path)

    result = sync.index_paths(config, [tmp_path / "approved" / "bad.md"], cwd=tmp_path)

    assert result.outcome == "succeeded"
    assert result.documents_written == 0
    assert result.ingest_errors == 1
    assert result.index_generation == 1
    assert result.processed == (("approved-memory", "bad.md"),)
    assert _ingest_error_paths(config.local.db_path) == ["bad.md"]


def test_index_identities_deletes_the_ingest_error_of_a_file_that_vanished(tmp_path):
    config = _config_with_one_ingest_error(tmp_path)
    (tmp_path / "approved" / "bad.md").unlink()

    result = sync.index_identities(config, [("approved-memory", "bad.md")])

    assert result.outcome == "succeeded"
    assert result.documents_deleted == 0  # counts documents rows only; the error row is removed but is not a document
    assert result.index_generation == 2
    assert result.processed == (("approved-memory", "bad.md"),)
    assert _ingest_error_paths(config.local.db_path) == []
    assert [doc["relative_path"] for doc in _dump_documents(config.local.db_path)] == ["a.md"]


def test_index_identities_leaves_an_unchanged_failing_file_alone(tmp_path):
    config = _config_with_one_ingest_error(tmp_path)
    before = _meta(config.local.db_path)["index_generation"]

    result = sync.index_identities(config, [("approved-memory", "bad.md")])

    assert result.outcome == "succeeded"
    assert result.documents_written == 0
    assert result.ingest_errors == 1
    assert result.index_generation == before == 1
    assert result.processed == (("approved-memory", "bad.md"),)
    assert _ingest_error_paths(config.local.db_path) == ["bad.md"]


def test_index_identities_counts_a_claimed_identity_outside_the_whitelist_as_processed(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "notes.txt", b"plain text\n")

    result = sync.index_identities(config, [("approved-memory", "notes.txt")])

    # Unlike a raw path, a claimed marker must be closable: the file is not a document of
    # this source, so there is nothing left to do and the identity is listed as processed.
    assert result.outcome == "succeeded"
    assert result.processed == (("approved-memory", "notes.txt"),)
    assert result.documents_written == 0


def test_index_identities_counts_a_repeated_identity_once(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")

    result = sync.index_identities(config, [("approved-memory", "a.md"), ["approved-memory", "a.md"]])

    assert result.outcome == "succeeded"
    assert result.documents_written == 1
    assert result.index_generation == 2
    assert result.processed == (("approved-memory", "a.md"),)


def test_index_identities_with_nothing_claimed_succeeds_without_writing(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    result = sync.index_identities(config, [])

    assert result.outcome == "succeeded"
    assert result.processed == ()
    assert result.index_generation == 1


def test_index_identities_leaves_an_identity_unprocessed_when_its_source_is_not_in_the_plan(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")

    result = sync.index_identities(config, [("removed-source", "x.md"), ("approved-memory", "b.md")])

    assert result.outcome == "partial"
    assert result.processed == (("approved-memory", "b.md"),)
    assert result.failed_sources == ("removed-source",)
    assert result.documents_written == 1


def test_index_identities_leaves_an_identity_unprocessed_when_its_source_cannot_be_listed(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    shutil.rmtree(tmp_path / "approved")

    result = sync.index_identities(config, [("approved-memory", "a.md")])

    assert result.outcome == "partial"
    assert result.processed == ()
    assert result.failed_sources == ("approved-memory",)
    assert result.documents_deleted == 0
    assert {d["relative_path"] for d in _dump_documents(config.local.db_path)} == {"a.md"}


@pytest.mark.parametrize("damage", ["planned_error", "no_root_path"])
def test_index_identities_leaves_an_identity_unprocessed_when_its_plan_cannot_restore_it(tmp_path, monkeypatch, damage):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")
    real_plan_run = sync.plan_run
    change = {"planned_error": {"planned_error": "simulated planned_error"}, "no_root_path": {"root_path": None}}[damage]

    def _plan_run_with_a_damaged_plan(cfg):
        run = real_plan_run(cfg)
        return dataclasses.replace(run, sources=tuple(dataclasses.replace(plan, **change) for plan in run.sources))

    monkeypatch.setattr(sync, "plan_run", _plan_run_with_a_damaged_plan)

    result = sync.index_identities(config, [("approved-memory", "a.md")])

    assert result.outcome == "partial"
    assert result.processed == ()
    assert result.failed_sources == ("approved-memory",)
    assert result.documents_written == 0


def test_index_identities_failure_after_a_partial_commit_reports_no_processed_identity(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")
    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")
    real_apply_document = sync.writer.apply_document

    def _flaky(conn, doc, *, source_kind, normalizer):
        if doc.parsed.file.relative_path == "b.md":
            raise RuntimeError("simulated failure on b.md")
        return real_apply_document(conn, doc, source_kind=source_kind, normalizer=normalizer)

    monkeypatch.setattr(sync.writer, "apply_document", _flaky)

    result = sync.index_identities(config, [("approved-memory", "a.md"), ("approved-memory", "b.md")])

    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    assert result.documents_written == 1
    assert result.processed == ()


def test_index_identities_defers_without_lock_when_no_index(tmp_path):
    config = _one_root_config(tmp_path)

    result = sync.index_identities(config, [("approved-memory", "a.md")])

    assert result.outcome == "deferred"
    assert result.reason_code == "no_index"
    assert not (config.local.state_dir / "writer.lock").exists()


def test_index_identities_wrapper_returns_lock_busy_when_db_exists_and_subprocess_holds_lock(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"

    holder = _spawn_lock_holder(config.local.state_dir / "writer.lock", hold_seconds=1.0)
    try:
        result = sync.index_identities(config, [("approved-memory", "a.md")])
        assert result.outcome == "deferred"
        assert result.reason_code == "lock_busy"
    finally:
        _reap(holder)


def test_index_identities_rejects_forged_lease_and_does_not_write_db(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).outcome == "succeeded"
    (tmp_path / "approved" / "a.md").write_bytes(b"---\nname: a\n---\nChanged body.\n")
    forged = object.__new__(WriterLease)
    forged.lock_path = config.local.state_dir / "writer.lock"
    forged._active = True

    with pytest.raises(InvalidLease):
        sync.index_identities_locked(config, forged, [("approved-memory", "a.md")])

    assert _meta(config.local.db_path)["index_generation"] == 1
