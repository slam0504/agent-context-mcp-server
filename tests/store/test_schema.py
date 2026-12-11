import os
import sqlite3
import threading
from pathlib import Path

import pytest

from agent_context.adapters.base import IngestError
from agent_context.store import schema


def _fresh_db(tmp_path):
    # Real first-build code (rebuild_locked, Part B) sets WAL before create_schema(); this
    # helper mirrors that so every test here starts from a realistic on-disk state unless
    # a test specifically wants to probe a non-WAL database (see the WAL test below).
    db_path = tmp_path / "index.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    schema.create_schema(conn)
    conn.commit()
    conn.close()
    return db_path


def _fresh_db_with_journal_mode(tmp_path, journal_mode, name="index.db"):
    db_path = tmp_path / name
    conn = sqlite3.connect(str(db_path))
    conn.execute(f"PRAGMA journal_mode={journal_mode}")
    schema.create_schema(conn)
    conn.commit()
    conn.close()
    return db_path


def test_open_writer_raises_file_not_found_for_missing_db(tmp_path, monkeypatch):
    db_path = tmp_path / "does-not-exist.db"
    # Even if a stale/racy existence check said True (the race this guards against:
    # Path.exists() succeeding right before the file is removed by another process),
    # open_writer() must still fail closed and never create an empty database file --
    # because it never does a separate check-then-open at all; it opens mode=rw
    # (existing-only) directly and lets SQLite itself be the single source of truth.
    monkeypatch.setattr(Path, "exists", lambda self: True)
    with pytest.raises(FileNotFoundError):
        schema.open_writer(db_path)
    monkeypatch.undo()
    assert not os.path.exists(str(db_path))


def test_open_writer_succeeds_on_matching_schema_version(tmp_path):
    db_path = _fresh_db(tmp_path)
    conn = schema.open_writer(db_path)
    assert schema.read_meta(conn)["schema_version"] == schema.SCHEMA_VERSION
    conn.close()


def test_open_writer_rejects_newer_schema_version_without_downgrading(tmp_path):
    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE meta SET schema_version = ?", (schema.SCHEMA_VERSION + 1,))
    conn.commit()
    conn.close()

    with pytest.raises(schema.SchemaMismatchError) as excinfo:
        schema.open_writer(db_path)
    assert excinfo.value.found == schema.SCHEMA_VERSION + 1
    assert excinfo.value.expected == schema.SCHEMA_VERSION

    # The database itself must be untouched (SchemaMismatchError closes the connection
    # without writing anything) -- still openable and still reporting the newer version.
    conn = sqlite3.connect(str(db_path))
    assert conn.execute("SELECT schema_version FROM meta").fetchone()[0] == schema.SCHEMA_VERSION + 1
    conn.close()


def test_open_writer_does_not_mutate_journal_mode_or_file_bytes_when_rejecting_a_newer_schema(tmp_path):
    # open_writer() must read schema_version with a plain, side-effect-free query before
    # mutating any PRAGMA, so a rejected (newer-schema) DB is never silently converted
    # from its original journal mode to WAL on disk.
    db_path = _fresh_db_with_journal_mode(tmp_path, "DELETE")
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE meta SET schema_version = ?", (schema.SCHEMA_VERSION + 1,))
    conn.commit()
    conn.close()
    before_bytes = db_path.read_bytes()

    with pytest.raises(schema.SchemaMismatchError):
        schema.open_writer(db_path)

    conn = sqlite3.connect(str(db_path))
    journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    conn.close()
    assert str(journal_mode).lower() == "delete"
    assert db_path.read_bytes() == before_bytes


def test_open_writer_rejects_older_schema_version_unless_allow_older_for_rebuild(tmp_path):
    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE meta SET schema_version = ?", (schema.SCHEMA_VERSION - 1,))
    conn.commit()
    conn.close()

    with pytest.raises(schema.SchemaMismatchError):
        schema.open_writer(db_path)

    conn = schema.open_writer(db_path, allow_older_for_rebuild=True)
    assert schema.read_meta(conn)["schema_version"] == schema.SCHEMA_VERSION - 1
    conn.close()


def test_open_writer_rejects_newer_schema_even_with_allow_older_for_rebuild(tmp_path):
    # allow_older_for_rebuild only ever widens what counts as acceptable in the OLDER
    # direction; a newer schema must still fail closed (no silent downgrade).
    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE meta SET schema_version = ?", (schema.SCHEMA_VERSION + 1,))
    conn.commit()
    conn.close()

    with pytest.raises(schema.SchemaMismatchError):
        schema.open_writer(db_path, allow_older_for_rebuild=True)


@pytest.mark.parametrize("filename", ["index?copy.db", "a#b.db", "a%b.db"])
def test_open_writer_opens_filenames_with_reserved_uri_characters(tmp_path, filename):
    # A naive f"file:{db_path}?mode=rw" URI would treat "?"/"#"/"%" in the filename
    # itself as URI syntax (query string / fragment / percent-escape), splitting e.g.
    # "index?copy.db" into filename "index" + query "copy.db" and opening/creating the
    # wrong sibling file instead of the real one.
    db_path = _fresh_db_with_journal_mode(tmp_path, "WAL", name=filename)

    conn = schema.open_writer(db_path)
    assert schema.read_meta(conn)["schema_version"] == schema.SCHEMA_VERSION
    conn.execute("INSERT INTO source_roots (source_root_id, kind) VALUES ('x', 'y')")
    conn.commit()
    conn.close()

    siblings = {p.name for p in tmp_path.iterdir()} - {
        db_path.name, db_path.name + "-wal", db_path.name + "-shm", db_path.name + "-journal",
    }
    assert siblings == set()


@pytest.mark.parametrize("filename", ["index?copy.db", "a#b.db", "a%b.db"])
def test_open_reader_opens_filenames_with_reserved_uri_characters(tmp_path, filename):
    db_path = _fresh_db_with_journal_mode(tmp_path, "WAL", name=filename)

    conn = schema.open_reader(db_path)
    assert schema.read_meta(conn)["schema_version"] == schema.SCHEMA_VERSION
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("INSERT INTO source_roots (source_root_id, kind) VALUES ('x', 'y')")
    conn.close()

    siblings = {p.name for p in tmp_path.iterdir()} - {
        db_path.name, db_path.name + "-wal", db_path.name + "-shm", db_path.name + "-journal",
    }
    assert siblings == set()


def test_open_reader_is_actually_read_only(tmp_path):
    db_path = _fresh_db(tmp_path)
    conn = schema.open_reader(db_path)
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("INSERT INTO source_roots (source_root_id, kind) VALUES ('x', 'y')")
    conn.close()


def test_open_reader_verifies_wal_journal_mode(tmp_path):
    db_path = tmp_path / "index.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=DELETE")
    schema.create_schema(conn)
    conn.commit()
    conn.close()

    with pytest.raises(RuntimeError):
        schema.open_reader(db_path)


def test_open_reader_rejects_schema_version_mismatch(tmp_path):
    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE meta SET schema_version = ?", (schema.SCHEMA_VERSION + 1,))
    conn.commit()
    conn.close()

    with pytest.raises(schema.SchemaMismatchError):
        schema.open_reader(db_path)


@pytest.mark.parametrize(
    "kind",
    ["arbitrary_bytes", "empty_file", "truncated_wal_header", "foreign_delete_sqlite", "foreign_wal_sqlite"],
)
def test_open_reader_rejects_foreign_or_truncated_files_without_creating_sidecars(tmp_path, kind):
    db_path = tmp_path / "foreign.db"
    if kind == "arbitrary_bytes":
        db_path.write_bytes(b"not an sqlite database\n" * 16)
    elif kind == "empty_file":
        db_path.write_bytes(b"")
    elif kind == "truncated_wal_header":
        seed = _fresh_db(tmp_path)
        db_path.write_bytes(seed.read_bytes()[:100])
        seed.unlink()
    else:
        journal_mode = "WAL" if kind == "foreign_wal_sqlite" else "DELETE"
        conn = sqlite3.connect(str(db_path), isolation_level=None)
        conn.execute(f"PRAGMA journal_mode={journal_mode}")
        conn.execute("CREATE TABLE other (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO other VALUES (1)")
        conn.close()

    before = {
        p.name: (p.stat().st_mtime_ns, p.read_bytes())
        for p in sorted(tmp_path.iterdir())
    }
    assert sorted(before) == [db_path.name]

    with pytest.raises(schema.SchemaMismatchError) as excinfo:
        schema.open_reader(db_path)
    assert excinfo.value.found is None

    after = {
        p.name: (p.stat().st_mtime_ns, p.read_bytes())
        for p in sorted(tmp_path.iterdir())
    }
    assert after == before


def test_open_reader_succeeds_when_meta_only_exists_in_wal_with_sidecars(tmp_path):
    db_path = tmp_path / "index.db"
    writer = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("BEGIN IMMEDIATE")
        schema.create_schema(writer)
        writer.commit()

        reader = schema.open_reader(db_path)
        try:
            assert schema.read_meta(reader)["schema_version"] == schema.SCHEMA_VERSION
            with pytest.raises(sqlite3.OperationalError):
                reader.execute("INSERT INTO source_roots (source_root_id, kind) VALUES ('x', 'y')")
        finally:
            reader.close()
    finally:
        writer.close()


def test_open_reader_succeeds_under_concurrent_wal_writes_and_passive_checkpoints(tmp_path):
    db_path = _fresh_db(tmp_path)
    stop_ev = threading.Event()
    ready_ev = threading.Event()
    writer_errors: list[BaseException] = []

    def _writer() -> None:
        iteration = 0
        try:
            while not stop_ev.is_set():
                iteration += 1
                w = schema.open_writer(db_path)
                try:
                    w.execute("BEGIN IMMEDIATE")
                    w.execute("DELETE FROM chunks")
                    for j in range(40):
                        w.execute(
                            "INSERT INTO chunks (source_root_id, relative_path, ordinal, heading_path, text, start_line, end_line) "
                            "VALUES ('s', ?, ?, '[]', ?, 1, 2)",
                            (f"doc-{j}.md", iteration, f"concurrent wal checkpoint text rev {iteration} doc {j} " * 5),
                        )
                    w.execute("UPDATE meta SET index_generation = ?", (iteration,))
                    w.commit()
                    w.execute("PRAGMA wal_checkpoint(PASSIVE)")
                finally:
                    w.close()
                if iteration == 1:
                    ready_ev.set()
        except BaseException as exc:
            writer_errors.append(exc)
            ready_ev.set()

    thread = threading.Thread(target=_writer, daemon=True)
    thread.start()
    try:
        assert ready_ev.wait(timeout=10.0)
        for _ in range(150):
            assert not writer_errors, f"writer failed: {writer_errors!r}"
            reader = schema.open_reader(db_path)
            try:
                reader.execute("BEGIN")
                meta = schema.read_meta(reader)
                assert meta["schema_version"] == schema.SCHEMA_VERSION
                reader.execute("SELECT COUNT(*) FROM chunks").fetchone()
                reader.execute("ROLLBACK")
            finally:
                reader.close()
    finally:
        stop_ev.set()
        thread.join(timeout=10.0)
    assert not writer_errors


def test_create_schema_sets_initial_meta_row(tmp_path):
    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path))
    meta = schema.read_meta(conn)
    assert meta["schema_version"] == schema.SCHEMA_VERSION
    assert meta["index_generation"] == 0
    assert meta["last_clean_generation"] is None
    assert meta["created_at"]
    conn.close()


def _competitor_db(db_path, journal_mode="DELETE"):
    # A pre-existing (or concurrently created) real database at the target path, with its
    # own table and journal mode, standing in for "some other process's data that
    # create_temp_database()/publish_temp_database() must never touch or mix WAL files
    # with" throughout the tests below.
    competitor = sqlite3.connect(str(db_path))
    competitor.execute(f"PRAGMA journal_mode={journal_mode}")
    competitor.execute("CREATE TABLE competitor (id INTEGER PRIMARY KEY)")
    competitor.execute("INSERT INTO competitor (id) VALUES (1)")
    competitor.commit()
    competitor.close()


def test_create_temp_database_creates_two_distinct_private_files_next_to_the_target(tmp_path):
    target = tmp_path / "index.db"
    temp_a = schema.create_temp_database(target)
    temp_b = schema.create_temp_database(target)
    try:
        assert temp_a.path != temp_b.path
        assert temp_a.path != target
        assert temp_b.path != target
        assert temp_a.path.parent == target.parent
        assert temp_b.path.parent == target.parent
        assert not target.exists()
        for temp in (temp_a, temp_b):
            mode = os.stat(temp.path).st_mode
            assert (mode & 0o777) == 0o600
    finally:
        temp_a.conn.close()
        temp_b.conn.close()


def _journal_mode(db_path):
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        conn.close()


def test_create_temp_database_never_touches_an_existing_target(tmp_path):
    target = tmp_path / "index.db"
    _competitor_db(target, journal_mode="DELETE")
    before = target.read_bytes()
    before_journal_mode = _journal_mode(target)

    temp = schema.create_temp_database(target)
    try:
        assert target.read_bytes() == before
        after_journal_mode = _journal_mode(target)
        assert str(after_journal_mode).lower() == str(before_journal_mode).lower() == "delete"
        verify = sqlite3.connect(str(target))
        try:
            assert verify.execute("SELECT id FROM competitor").fetchall() == [(1,)]
        finally:
            verify.close()
    finally:
        temp.conn.close()


def test_create_temp_database_removes_its_temp_file_when_connect_fails(tmp_path, monkeypatch):
    target = tmp_path / "index.db"

    def _failing_connect(*args, **kwargs):
        raise sqlite3.OperationalError("injected connect failure")

    monkeypatch.setattr(schema.sqlite3, "connect", _failing_connect)

    with pytest.raises(sqlite3.OperationalError, match="injected connect failure"):
        schema.create_temp_database(target)

    assert sorted(p.name for p in tmp_path.iterdir()) == []


def test_create_temp_database_closes_and_removes_its_temp_file_when_a_pragma_fails(tmp_path, monkeypatch):
    target = tmp_path / "index.db"
    real_connect = sqlite3.connect
    opened = []

    class _PragmaFailingConnection:
        def __init__(self, conn):
            self._conn = conn
            self.closed = False

        def execute(self, sql, *args):
            if sql.startswith("PRAGMA"):
                raise sqlite3.OperationalError("injected pragma failure")
            return self._conn.execute(sql, *args)

        def close(self):
            self.closed = True
            self._conn.close()

    def _connect(*args, **kwargs):
        wrapper = _PragmaFailingConnection(real_connect(*args, **kwargs))
        opened.append(wrapper)
        return wrapper

    monkeypatch.setattr(schema.sqlite3, "connect", _connect)

    with pytest.raises(sqlite3.OperationalError, match="injected pragma failure"):
        schema.create_temp_database(target)

    assert len(opened) == 1 and opened[0].closed
    assert sorted(p.name for p in tmp_path.iterdir()) == []


def test_create_temp_database_reraises_the_original_error_with_a_note_when_cleanup_also_fails(tmp_path, monkeypatch):
    target = tmp_path / "index.db"
    real_connect = sqlite3.connect

    class _PragmaFailingConnection:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, *args):
            if sql.startswith("PRAGMA"):
                raise sqlite3.OperationalError("injected pragma failure")
            return self._conn.execute(sql, *args)

        def close(self):
            # Actually release the real connection so this test does not itself leak an
            # unclosed sqlite3.Connection, while still raising to simulate a close()
            # that fails from the caller's point of view.
            self._conn.close()
            raise RuntimeError("injected close failure")

    def _connect(*args, **kwargs):
        return _PragmaFailingConnection(real_connect(*args, **kwargs))

    monkeypatch.setattr(schema.sqlite3, "connect", _connect)

    with pytest.raises(sqlite3.OperationalError, match="injected pragma failure") as excinfo:
        schema.create_temp_database(target)

    notes = getattr(excinfo.value, "__notes__", [])
    assert any("cleanup failed" in note for note in notes)
    # The close() failure must not stop _remove_owned_temp_files from being attempted.
    assert sorted(p.name for p in tmp_path.iterdir()) == []


def test_publish_temp_database_links_to_target_and_removes_the_temp_name(tmp_path):
    target = tmp_path / "index.db"
    temp = schema.create_temp_database(target)
    schema.create_schema(temp.conn)
    temp.conn.commit()
    temp_path = temp.path

    schema.publish_temp_database(temp, target)

    assert target.exists()
    assert not temp_path.exists()
    conn = sqlite3.connect(str(target))
    try:
        assert schema.read_meta(conn)["schema_version"] == schema.SCHEMA_VERSION
    finally:
        conn.close()


def test_publish_temp_database_raises_file_exists_error_without_modifying_an_existing_target(tmp_path):
    target = tmp_path / "index.db"
    _competitor_db(target, journal_mode="DELETE")
    before = target.read_bytes()

    temp = schema.create_temp_database(target)
    schema.create_schema(temp.conn)
    temp.conn.commit()

    with pytest.raises(FileExistsError):
        schema.publish_temp_database(temp, target)

    assert target.read_bytes() == before
    assert temp.path.exists(), "temp file must still be around for the caller to discard"


def test_publish_temp_database_refuses_to_publish_while_a_wal_file_remains(tmp_path):
    target = tmp_path / "index.db"
    temp = schema.create_temp_database(target)
    schema.create_schema(temp.conn)
    wal_path = temp.path.with_name(temp.path.name + "-wal")
    assert wal_path.exists()

    # A second, straggling connection to the same temp file means temp.conn is not the
    # LAST connection when publish_temp_database() closes it, so SQLite's own
    # checkpoint-on-close does not run and the -wal file survives -- the one realistic way
    # this can happen is the caller's own checkpoint not having actually completed (e.g. a
    # reader it forgot about), which is exactly what this guard must catch instead of
    # silently publishing a main file with stale/missing WAL state.
    straggler = sqlite3.connect(f"{temp.path.resolve().as_uri()}?mode=rw", uri=True)
    straggler.execute("PRAGMA journal_mode=WAL")

    try:
        with pytest.raises(RuntimeError):
            schema.publish_temp_database(temp, target)
        assert not target.exists()
        assert wal_path.exists()
    finally:
        straggler.close()


def test_discard_temp_database_deletes_the_file_and_its_wal_and_shm_siblings(tmp_path):
    target = tmp_path / "index.db"
    temp = schema.create_temp_database(target)
    schema.create_schema(temp.conn)
    temp.conn.commit()
    wal_path = temp.path.with_name(temp.path.name + "-wal")
    shm_path = temp.path.with_name(temp.path.name + "-shm")

    discarded = schema.discard_temp_database(temp)

    assert discarded is True
    assert not temp.path.exists()
    assert not wal_path.exists()
    assert not shm_path.exists()


def test_discard_temp_database_does_not_delete_a_file_that_was_replaced_by_a_different_inode(tmp_path):
    target = tmp_path / "index.db"
    temp = schema.create_temp_database(target)
    temp.conn.close()

    # Simulate the one competing scenario the module's docstring says it does NOT defend
    # against (a process with the same user identity deliberately swapping the private
    # temp file) -- discard_temp_database() must still refuse to delete whatever now
    # occupies that path, because it is no longer the file this TempDatabase claimed.
    replacement = tmp_path / "replacement.db"
    _competitor_db(replacement, journal_mode="DELETE")
    os.replace(replacement, temp.path)

    discarded = schema.discard_temp_database(temp)

    assert discarded is False
    assert temp.path.exists()
    verify = sqlite3.connect(str(temp.path))
    try:
        assert verify.execute("SELECT id FROM competitor").fetchall() == [(1,)]
    finally:
        verify.close()


def test_fts_sync_triggers_keep_chunks_fts_consistent_through_insert_update_delete(tmp_path):
    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path))

    conn.execute(
        "INSERT INTO chunks (source_root_id, relative_path, ordinal, heading_path, text, start_line, end_line) "
        "VALUES ('s', 'a.md', 0, '[]', 'alpha content', 1, 1)"
    )
    conn.commit()
    schema.fts_integrity_check(conn)
    assert conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'alpha'").fetchall()

    conn.execute("UPDATE chunks SET text = 'beta content' WHERE relative_path = 'a.md'")
    conn.commit()
    schema.fts_integrity_check(conn)
    assert conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'alpha'").fetchall() == []
    assert conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'beta'").fetchall()

    conn.execute("DELETE FROM chunks WHERE relative_path = 'a.md'")
    conn.commit()
    schema.fts_integrity_check(conn)
    assert conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'beta'").fetchall() == []

    conn.close()


def test_drop_all_then_create_schema_round_trips_in_one_transaction(tmp_path):
    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    conn.execute(
        "INSERT INTO chunks (source_root_id, relative_path, ordinal, heading_path, text, start_line, end_line) "
        "VALUES ('s', 'a.md', 0, '[]', 'alpha content', 1, 1)"
    )

    conn.execute("BEGIN IMMEDIATE")
    schema.drop_all(conn)
    schema.create_schema(conn)
    conn.commit()

    # Fresh schema: the old chunk is gone and chunks_fts stays in sync (would raise on
    # integrity-check if drop_all()/create_schema() left a stale external-content index).
    assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0
    schema.fts_integrity_check(conn)
    meta = schema.read_meta(conn)
    assert meta["schema_version"] == schema.SCHEMA_VERSION
    assert meta["index_generation"] == 0
    conn.close()


def test_drop_all_then_create_schema_rolls_back_atomically_on_mid_transaction_failure(tmp_path, monkeypatch):
    # Every DDL statement must go through conn.execute(), never conn.executescript()
    # (which implicitly COMMITs any pending transaction before running and leaves none
    # open afterward), so a failure partway through drop_all()/create_schema() stays
    # inside the caller's BEGIN IMMEDIATE transaction and rollback() actually undoes it.
    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    conn.execute(
        "INSERT INTO chunks (source_root_id, relative_path, ordinal, heading_path, text, start_line, end_line) "
        "VALUES ('s', 'a.md', 0, '[]', 'alpha content', 1, 1)"
    )
    conn.commit()
    original_schema_version = schema.read_meta(conn)["schema_version"]

    def _boom(conn):
        raise RuntimeError("simulated failure mid create_schema")

    monkeypatch.setattr(schema, "create_fts_triggers", _boom)

    conn.execute("BEGIN IMMEDIATE")
    schema.drop_all(conn)
    assert conn.in_transaction is True  # drop_all() must not auto-commit the DROPs

    with pytest.raises(RuntimeError):
        schema.create_schema(conn)
    assert conn.in_transaction is True  # the failing step must not have auto-committed either

    conn.rollback()
    assert conn.in_transaction is False

    assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 1
    assert conn.execute("SELECT text FROM chunks WHERE relative_path = 'a.md'").fetchone()[0] == "alpha content"
    assert schema.read_meta(conn)["schema_version"] == original_schema_version
    conn.close()


def test_ingest_errors_error_kind_check_constraint_matches_ingest_error_literal(tmp_path):
    # Front-door proof that the CHECK constraint's value domain is EXACTLY
    # IngestError.error_kind's Literal values (prerequisites doc item 3.1) -- not just "a
    # reasonable-looking list someone typed twice". get_type_hints resolves the forward
    # reference string left by `from __future__ import annotations` in adapters/base.py.
    import typing

    hints = typing.get_type_hints(IngestError)
    literal_values = set(typing.get_args(hints["error_kind"]))
    assert literal_values == set(schema.ERROR_KINDS)

    db_path = _fresh_db(tmp_path)
    conn = sqlite3.connect(str(db_path))
    for kind in schema.ERROR_KINDS:
        conn.execute(
            "INSERT INTO ingest_errors (source_root_id, relative_path, error_kind, message, ingest_fingerprint, first_seen, last_seen) "
            "VALUES (?, ?, ?, 'm', 'fp', 't', 't')",
            (f"s-{kind}", "x.md", kind),
        )
    conn.commit()

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO ingest_errors (source_root_id, relative_path, error_kind, message, ingest_fingerprint, first_seen, last_seen) "
            "VALUES ('s-bad', 'x.md', 'not_a_real_kind', 'm', 'fp', 't', 't')"
        )
    conn.close()
