import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from agent_context.config.models import (
    AppConfig,
    LocalConfig,
    Overrides,
    ScanRoot,
    SourceKindPolicy,
    SourceRoot,
    WakeSettings,
)
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.ownership.identity import RepoIdentityCollisionError
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump
from agent_context.store.lock import InvalidLease, WriterLease, WriterLock


def _approved_policy():
    return SourceKindPolicy(
        source_kind="approved_memory", authority_ceiling=Authority.APPROVED, default_authority=Authority.APPROVED,
        default_scope=Scope.GLOBAL, default_policy=RetrievalPolicy.AUTO_BODY,
        include_globs=("*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000, chunked=False,
    )



def _config(tmp_path, roots=(), overrides=None, scan_roots=()):
    local = LocalConfig(
        roots=tuple(roots), scan_roots=tuple(scan_roots), discovered_sources=(), wake=WakeSettings(),
        state_dir=tmp_path / "state", db_path=tmp_path / "state" / "index.db",
    )
    return AppConfig(
        policies={"approved_memory": _approved_policy()},
        overrides=overrides or Overrides(documents={}, claude_slug_aliases={}),
        local=local,
    )


def _one_root_config(tmp_path, *, required=True):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=required)
    return _config(tmp_path, roots=[root])


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_rebuild_first_build_creates_db_and_publishes(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nHello body.\n")

    result = sync.rebuild(config)

    assert result.outcome == "succeeded"
    assert result.reason_code is None
    assert result.documents_written == 1
    assert result.ingest_errors == 0
    assert result.clean is True
    assert result.index_generation == 1
    assert config.local.db_path.exists()
    # No leftover temp build files beside the published DB.
    leftovers = [p for p in config.local.db_path.parent.iterdir() if p.name.startswith(".index.db.build-")]
    assert leftovers == []

    conn = schema.open_reader(config.local.db_path)
    try:
        meta = schema.read_meta(conn)
    finally:
        conn.close()
    assert meta["last_clean_generation"] == 1


def test_rebuild_first_build_not_clean_does_not_publish(tmp_path):
    # Required root does not exist -> enumerate_source() returns an error, not
    # optional_missing (required=True) -- the run is not clean, so nothing is published.
    config = _one_root_config(tmp_path)

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "incomplete_run"
    assert result.clean is False
    assert result.failed_sources == ("approved-memory",)
    assert not config.local.db_path.exists()


def test_rebuild_first_build_single_document_error_still_completes_with_errors(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "good.md", b"---\nname: good\n---\nBody.\n")
    _write(tmp_path / "approved" / "bad.md", b"\xff\xfe not utf-8")

    result = sync.rebuild(config)

    assert result.outcome == "completed_with_errors"
    assert result.reason_code is None
    assert result.documents_written == 1
    assert result.ingest_errors == 1
    assert result.clean is True
    assert config.local.db_path.exists()

    conn = schema.open_reader(config.local.db_path)
    try:
        meta = schema.read_meta(conn)
        dump = canonical_dump(conn)
    finally:
        conn.close()
    assert meta["last_clean_generation"] == 1
    assert len(dump["documents"]) == 1
    assert len(dump["ingest_errors"]) == 1


def test_rebuild_first_build_failure_discards_temp_database(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    def _boom(conn, doc, *, source_kind, normalizer):
        raise RuntimeError("simulated apply_document failure")

    monkeypatch.setattr(sync.writer, "apply_document", _boom)

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    assert not config.local.db_path.exists()
    state_dir = config.local.state_dir
    leftover_build_files = [p for p in state_dir.iterdir() if ".build-" in p.name] if state_dir.exists() else []
    assert leftover_build_files == []


def test_rebuild_aborts_when_an_unreferenced_scan_root_is_broken(tmp_path):
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    broken = ScanRoot(scan_root_id="broken", path=tmp_path / "does-not-exist", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = _config(tmp_path, roots=[root], scan_roots=[broken])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "incomplete_run"
    assert result.clean is False
    assert not config.local.db_path.exists()


def test_rebuild_aborts_when_slug_indexing_is_incomplete(tmp_path, monkeypatch):
    import os

    (tmp_path / "scan" / "blocked").mkdir(parents=True)
    root = SourceRoot(source_root_id="approved-memory", kind="approved_memory", path=tmp_path / "approved", canonical=True, required=True)
    scan_root = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = _config(tmp_path, roots=[root], scan_roots=[scan_root])
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    real_scandir = os.scandir

    def _flaky_scandir(path="."):
        if not isinstance(path, int) and Path(os.fsdecode(os.fspath(path))) == tmp_path / "scan" / "blocked":
            raise PermissionError("simulated permission error")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", _flaky_scandir)

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "incomplete_run"
    assert result.clean is False
    assert not config.local.db_path.exists()


def test_rebuild_existing_db_rewrites_and_bumps_generation(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody one.\n")
    first = sync.rebuild(config)
    assert first.outcome == "succeeded"
    assert first.index_generation == 1

    _write(tmp_path / "approved" / "b.md", b"---\nname: b\n---\nBody two.\n")
    second = sync.rebuild(config)

    assert second.outcome == "succeeded"
    assert second.documents_written == 2
    assert second.index_generation == 2

    conn = schema.open_reader(config.local.db_path)
    try:
        meta = schema.read_meta(conn)
        dump = canonical_dump(conn)
    finally:
        conn.close()
    assert meta["last_clean_generation"] == 2
    assert len(dump["documents"]) == 2
    assert {doc["relative_path"] for doc in dump["documents"]} == {"a.md", "b.md"}


def test_rebuild_existing_db_not_clean_leaves_db_untouched(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    first = sync.rebuild(config)
    assert first.outcome == "succeeded"

    conn = schema.open_reader(config.local.db_path)
    try:
        dump_before = canonical_dump(conn)
        meta_before = schema.read_meta(conn)
    finally:
        conn.close()

    # Make the root disappear out from under an existing, otherwise-successful DB.
    shutil.rmtree(tmp_path / "approved")

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "incomplete_run"

    conn = schema.open_reader(config.local.db_path)
    try:
        dump_after = canonical_dump(conn)
        meta_after = schema.read_meta(conn)
    finally:
        conn.close()
    assert dump_after == dump_before
    assert meta_after == meta_before


def test_rebuild_existing_db_transaction_failure_rolls_back_and_reports_the_unchanged_generation(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    assert sync.rebuild(config).index_generation == 1
    conn = schema.open_reader(config.local.db_path)
    try:
        dump_before = canonical_dump(conn)
    finally:
        conn.close()

    def _boom(conn, doc, *, source_kind, normalizer):
        raise RuntimeError("simulated apply_document failure")

    monkeypatch.setattr(sync.writer, "apply_document", _boom)

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    assert result.documents_written == 0
    assert result.index_generation == 1
    conn = schema.open_reader(config.local.db_path)
    try:
        assert canonical_dump(conn) == dump_before
    finally:
        conn.close()


def test_rebuild_transaction_failure_on_an_older_meta_layout_rolls_back_the_recreate(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE meta (schema_version INTEGER NOT NULL, created_at TEXT NOT NULL)")
    conn.execute("INSERT INTO meta VALUES (0, '2020-01-01T00:00:00+00:00')")
    conn.close()
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    def _boom(conn, doc, *, source_kind, normalizer):
        raise RuntimeError("simulated apply_document failure")

    monkeypatch.setattr(sync.writer, "apply_document", _boom)

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "transaction_failed"
    # The old meta table has no index_generation column, so there is no generation to report.
    assert result.index_generation is None
    conn = sqlite3.connect(f"{config.local.db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        assert conn.execute("SELECT schema_version FROM meta").fetchall() == [(0,)]
    finally:
        conn.close()


def test_rebuild_recovers_older_schema_in_the_same_transaction(tmp_path):
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    conn.execute("UPDATE meta SET schema_version = 0")
    conn.close()

    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    result = sync.rebuild(config)

    assert result.outcome == "succeeded"
    assert result.documents_written == 1

    conn = schema.open_reader(config.local.db_path)
    try:
        meta = schema.read_meta(conn)
    finally:
        conn.close()
    assert meta["schema_version"] == schema.SCHEMA_VERSION


def test_rebuild_recovers_a_genuinely_older_meta_layout(tmp_path):
    # A real version-0 database does not have today's meta columns, so rebuild must decide
    # "older, recreate everything" from schema_version alone.
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE meta (schema_version INTEGER NOT NULL, created_at TEXT NOT NULL)")
    conn.execute("INSERT INTO meta VALUES (0, '2020-01-01T00:00:00+00:00')")
    conn.execute("CREATE TABLE documents (legacy_id TEXT)")
    conn.execute("INSERT INTO documents VALUES ('legacy')")
    conn.close()

    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    result = sync.rebuild(config)

    assert result.outcome == "succeeded"
    assert result.documents_written == 1
    assert result.index_generation == 1

    conn = schema.open_reader(config.local.db_path)
    try:
        meta = schema.read_meta(conn)
        dump = canonical_dump(conn)
    finally:
        conn.close()
    assert meta["schema_version"] == schema.SCHEMA_VERSION
    assert [doc["relative_path"] for doc in dump["documents"]] == ["a.md"]


def test_rebuild_fails_closed_on_newer_schema_and_leaves_db_untouched(tmp_path):
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    conn.execute(f"UPDATE meta SET schema_version = {schema.SCHEMA_VERSION + 1}")
    conn.close()

    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "schema_newer"

    conn = sqlite3.connect(f"{config.local.db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        (version,) = conn.execute("SELECT schema_version FROM meta").fetchone()
    finally:
        conn.close()
    assert version == schema.SCHEMA_VERSION + 1


def _snapshot(db_path: Path) -> list:
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        objects = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name").fetchall()
        meta = conn.execute("SELECT * FROM meta").fetchall()
    finally:
        conn.close()
    return [objects, meta]


@pytest.mark.parametrize("kind", ["key_value_meta", "non_numeric_version", "missing_meta_row"])
def test_rebuild_fails_closed_with_schema_mismatch_when_the_stored_version_is_unreadable(tmp_path, kind):
    config = _one_root_config(tmp_path)
    config.local.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.local.db_path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    if kind == "key_value_meta":
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO meta VALUES ('created_at', '2020-01-01T00:00:00+00:00')")
    else:
        schema.create_schema(conn)
        if kind == "non_numeric_version":
            conn.execute("UPDATE meta SET schema_version = 'abc'")
        else:
            conn.execute("DELETE FROM meta")
    conn.close()
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    before = _snapshot(config.local.db_path)

    result = sync.rebuild(config)

    # Nothing says this database is ours or newer, so it is neither recreated nor
    # reported as "newer": the schema is simply not what this version can work with.
    assert result.outcome == "failed"
    assert result.reason_code == "schema_mismatch"
    assert _snapshot(config.local.db_path) == before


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
def test_rebuild_reports_an_unusable_index_file_as_schema_mismatch_and_leaves_it_untouched(tmp_path, kind):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    _make_unusable_index(config.local.db_path, kind)
    before = _index_files(config.local.db_path)

    result = sync.rebuild(config)

    # The tool cannot tell whether this file is one of its own indexes, so it neither
    # replaces nor repairs it: it names the file and asks for a human decision.
    assert result.outcome == "failed"
    assert result.reason_code == "schema_mismatch"
    _assert_names_the_file_and_the_manual_removal(result.message, config.local.db_path)
    assert _index_files(config.local.db_path) == before


def test_rebuild_locked_rejects_forged_lease_and_does_not_write_db(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    forged = object.__new__(WriterLease)
    forged.lock_path = config.local.state_dir / "writer.lock"
    forged._active = True

    with pytest.raises(InvalidLease):
        sync.rebuild_locked(config, forged)
    assert not config.local.db_path.exists()


def test_rebuild_locked_rejects_mismatched_lease_and_does_not_write_db(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    with WriterLock(tmp_path / "other.lock") as lease:
        with pytest.raises(InvalidLease):
            sync.rebuild_locked(config, lease)
    assert not config.local.db_path.exists()


def test_rebuild_locked_rejects_stale_lease_and_does_not_write_db(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    with WriterLock(config.local.state_dir / "writer.lock") as lease:
        pass

    with pytest.raises(InvalidLease):
        sync.rebuild_locked(config, lease)
    assert not config.local.db_path.exists()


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



def test_rebuild_wrapper_returns_deferred_lock_busy_when_subprocess_holds_lock(tmp_path):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")
    lock_path = config.local.state_dir / "writer.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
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

        result = sync.rebuild(config)

        assert result.outcome == "deferred"
        assert result.reason_code == "lock_busy"
        assert not config.local.db_path.exists()
    finally:
        holder.wait(timeout=5)
        holder.stdout.close()
        holder.stderr.close()
        assert holder.returncode == 0


def test_rebuild_maps_duplicate_source_root_id_to_identity_collision(tmp_path):
    root_a = SourceRoot(source_root_id="dup", kind="approved_memory", path=tmp_path / "a", canonical=True, required=False)
    root_b = SourceRoot(source_root_id="dup", kind="approved_memory", path=tmp_path / "b", canonical=True, required=False)
    config = _config(tmp_path, roots=[root_a, root_b])

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "identity_collision"
    assert not config.local.db_path.exists()


def test_rebuild_maps_repo_identity_collision_to_identity_collision(tmp_path, monkeypatch):
    config = _one_root_config(tmp_path)
    _write(tmp_path / "approved" / "a.md", b"---\nname: a\n---\nBody.\n")

    import agent_context.pipeline as pipeline_module

    def _boom(evidence):
        raise RepoIdentityCollisionError("repo-local:deadbeef", [Path("/a/.git"), Path("/b/.git")])

    monkeypatch.setattr(pipeline_module, "classify_repo_evidence", _boom)

    result = sync.rebuild(config)

    assert result.outcome == "failed"
    assert result.reason_code == "identity_collision"
    assert not config.local.db_path.exists()
