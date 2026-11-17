import sqlite3
import threading

import pytest

from agent_context.query import snapshot as snapshot_mod
from agent_context.query.errors import INDEX_UNAVAILABLE, QueryError
from agent_context.query.snapshot import Freshness, observe_freshness, read_snapshot
from agent_context.runtime import observe as observe_mod
from agent_context.runtime import pending
from agent_context.store import schema, sync


def test_snapshot_meta_and_query_share_one_transaction(indexed_project):
    before_ids = None
    outcome = {}
    with read_snapshot(indexed_project.db_path) as (conn, meta):
        generation = meta["index_generation"]
        before_ids = {r[0] for r in conn.execute("SELECT relative_path FROM documents")}

        def writer():
            indexed_project.add_global_doc("late-arrival.md", "Added while a reader snapshot is open.\n")
            outcome["done"] = True

        thread = threading.Thread(target=writer)
        thread.start()
        thread.join(timeout=60)
        assert not thread.is_alive(), "writer blocked while a reader transaction was open"
        assert outcome.get("done")
        after_ids = {r[0] for r in conn.execute("SELECT relative_path FROM documents")}
        assert "late-arrival.md" not in after_ids and after_ids == before_ids
        assert conn.execute("SELECT index_generation FROM meta").fetchone()[0] == generation
    # the writer's commit is real: a fresh snapshot sees it and a newer generation
    with read_snapshot(indexed_project.db_path) as (conn, meta):
        assert meta["index_generation"] > generation
        assert conn.execute("SELECT 1 FROM documents WHERE relative_path = 'late-arrival.md'").fetchone()


def test_snapshot_connection_is_read_only_and_closed(indexed_project):
    with read_snapshot(indexed_project.db_path) as (conn, meta):
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM documents")
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


def test_missing_db_is_index_unavailable(tmp_path):
    with pytest.raises(QueryError) as e, read_snapshot(tmp_path / "none.sqlite3"):
        pass
    assert e.value.code == INDEX_UNAVAILABLE and "no_index" in e.value.message
    assert str(tmp_path) not in e.value.message
    assert not (tmp_path / "none.sqlite3").exists()
    assert list(tmp_path.iterdir()) == []


def test_newer_schema_is_index_unavailable(indexed_project):
    conn = sqlite3.connect(indexed_project.db_path)
    conn.execute("UPDATE meta SET schema_version = ?", (schema.SCHEMA_VERSION + 1,))
    conn.commit()
    conn.close()
    with pytest.raises(QueryError) as e, read_snapshot(indexed_project.db_path):
        pass
    assert e.value.code == INDEX_UNAVAILABLE and "schema_newer" in e.value.message
    assert str(indexed_project.db_path) not in e.value.message


def test_older_or_foreign_schema_is_schema_mismatch(tmp_path):
    db = tmp_path / "foreign.sqlite3"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE unrelated (x)")
    conn.commit()
    conn.close()
    with pytest.raises(QueryError) as e, read_snapshot(db):
        pass
    assert e.value.code == INDEX_UNAVAILABLE and "schema_mismatch" in e.value.message


def test_non_wal_journal_is_index_unavailable(tmp_path):
    db = tmp_path / "delete-mode.sqlite3"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode=DELETE")
    schema.create_schema(conn)
    conn.commit()
    conn.close()
    with pytest.raises(QueryError) as e, read_snapshot(db):
        pass
    assert e.value.code == INDEX_UNAVAILABLE and str(tmp_path) not in e.value.message


def _meta(indexed_project):
    with read_snapshot(indexed_project.db_path) as (_conn, meta):
        return dict(meta)


def test_clean_index_is_not_stale(indexed_project, clock):
    meta = _meta(indexed_project)
    f = observe_freshness(indexed_project.config, indexed_project.layout, meta, clock=clock)
    assert isinstance(f, Freshness)
    assert f.observed_state == "clean" and f.reason is None and f.stale is False and f.pending_work == 0
    assert f.index_generation == meta["index_generation"]
    assert f.last_clean_generation == meta["last_clean_generation"]
    assert f.last_reconcile_completed_at == meta["last_reconcile_completed_at"]


def test_dirty_marker_makes_it_requested_and_counts(indexed_project, clock):
    path = indexed_project.approved_dir / "global-style.md"
    pending.write_marker(indexed_project.layout, pending.new_marker(path.resolve(), reason="test", tool=None, clock=clock))
    f = observe_freshness(indexed_project.config, indexed_project.layout, _meta(indexed_project), clock=clock)
    assert f.observed_state == "requested" and f.pending_work == 1 and f.stale is True


def _raise_permission_error(layout):
    raise PermissionError("denied")


def test_unreadable_state_dir_is_failed_state_unreadable(indexed_project, clock, monkeypatch):
    monkeypatch.setattr(observe_mod, "pending_summary", _raise_permission_error)
    f = observe_freshness(indexed_project.config, indexed_project.layout, _meta(indexed_project), clock=clock)
    assert (f.observed_state, f.reason, f.pending_work, f.stale) == ("failed", "state_unreadable", None, True)


def test_second_pending_census_failure_is_also_state_unreadable(indexed_project, clock, monkeypatch):
    monkeypatch.setattr(snapshot_mod, "pending_summary", _raise_permission_error)
    f = observe_freshness(indexed_project.config, indexed_project.layout, _meta(indexed_project), clock=clock)
    assert (f.observed_state, f.reason, f.pending_work, f.stale) == ("failed", "state_unreadable", None, True)


def test_unavailable_db_is_reported_as_unavailable(indexed_project, clock):
    meta = _meta(indexed_project)
    indexed_project.db_path.unlink()
    f = observe_freshness(indexed_project.config, indexed_project.layout, meta, clock=clock)
    assert f.observed_state == "unavailable" and f.stale is True


def test_reader_leaves_state_dir_untouched(indexed_project, clock, dir_snapshot):
    state = indexed_project.layout.root

    def comparable():
        # SQLite itself touches the WAL index (-shm) mtime on every WAL read; that is the
        # engine, not a state file. Its name and bytes must still be unchanged.
        return {k: (v[0], None if k.endswith("-shm") else v[1]) if v else v for k, v in dir_snapshot(state).items()}

    before = comparable()
    with read_snapshot(indexed_project.db_path) as (conn, meta):
        conn.execute("SELECT count(*) FROM documents").fetchone()
        observe_freshness(indexed_project.config, indexed_project.layout, meta, clock=clock)
    assert comparable() == before
