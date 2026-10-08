import dataclasses
import fcntl
import os
import sqlite3
import threading
from datetime import timedelta
from pathlib import Path

import pytest

from agent_context.runtime.observe import (
    classify_db,
    due_tracks,
    is_fatal,
    notice_key,
    observe,
)
from agent_context.runtime.pending import (
    PendingSummary,
    claim,
    create_request,
    marker_key,
    new_marker,
    new_run_id,
    write_marker,
)
from agent_context.runtime.statefiles import StateLayout
from agent_context.runtime.status import (
    HEARTBEAT_STALE_SECONDS,
    StatusFile,
    TrackState,
    write_status,
)
from agent_context.store import schema
from agent_context.store.lock import WriterLock


def _summary(*, full_sync=0, incremental=0, processing=0):
    return PendingSummary(full_sync, incremental, 0, processing, None, 0)


def _failed_track(now, *, retry_in):
    return TrackState("failed", 1, now + timedelta(seconds=retry_in), "transaction_failed", None, ())


def _idle(**tracks):
    return dataclasses.replace(StatusFile.initial(), **tracks)


def _running(clock, *, heartbeat_offset=0.0, generation=3):
    return dataclasses.replace(
        StatusFile.initial(), run_id="r1", state="running", operation="reconcile", started_at=clock.now(),
        heartbeat_at=clock.now() + timedelta(seconds=heartbeat_offset), status_generation=generation,
    )


def _failed(result="failed"):
    return TrackState(result, 1, None, "transaction_failed", None, ())


def _ok_db(runtime_config, make_db, *, last_clean_generation=1):
    return make_db(runtime_config.local.db_path, last_clean_generation=last_clean_generation)


def _observe(runtime_config, layout, clock):
    return observe(runtime_config, layout, clock=clock)


def _marker(layout, clock, name="a.md"):
    write_marker(layout, new_marker(Path("/work") / name, reason="post_tool_use", tool=None, clock=clock))


def test_classify_missing_db_creates_nothing_not_even_its_directory(tmp_path):
    db_path = tmp_path / "not-yet" / "index.db"
    assert classify_db(db_path) == "missing"
    assert not db_path.parent.exists()


@pytest.mark.parametrize(
    ("schema_version", "expected"),
    [(schema.SCHEMA_VERSION, "ok"), (schema.SCHEMA_VERSION - 1, "older"), (schema.SCHEMA_VERSION + 1, "newer")],
)
def test_classify_recognizes_our_database_by_schema_version_and_leaves_the_main_file_alone(
    tmp_path, make_db, dir_snapshot, schema_version, expected,
):
    db_path = make_db(tmp_path / "db" / "index.db", schema_version=schema_version)
    before = dir_snapshot(db_path.parent)
    assert classify_db(db_path) == expected
    after = dir_snapshot(db_path.parent)
    assert {name: after[name] for name in before} == before
    assert set(after) - set(before) <= {"index.db-wal", "index.db-shm"}


def _foreign_sqlite(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE unrelated (x INTEGER)")
    conn.execute("INSERT INTO unrelated VALUES (1)")
    conn.commit()
    conn.close()
    return path


def _garbage(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"this is not an sqlite database" * 20)
    return path


def _truncated(path, make_db):
    make_db(path)
    path.write_bytes(path.read_bytes()[:100])
    return path


def _non_wal(path, make_db):
    return make_db(path, journal_mode="DELETE")


@pytest.mark.parametrize("kind", ["foreign_sqlite", "garbage", "truncated", "non_wal"])
def test_classify_unrecognized_database_leaves_the_whole_directory_untouched(tmp_path, make_db, dir_snapshot, kind):
    path = tmp_path / "db" / "index.db"
    {
        "foreign_sqlite": lambda: _foreign_sqlite(path),
        "garbage": lambda: _garbage(path),
        "truncated": lambda: _truncated(path, make_db),
        "non_wal": lambda: _non_wal(path, make_db),
    }[kind]()
    before = dir_snapshot(path.parent)
    assert classify_db(path) == "unrecognized"
    assert dir_snapshot(path.parent) == before


def test_classify_a_directory_in_place_of_the_database_is_unrecognized(tmp_path):
    (tmp_path / "index.db").mkdir()
    assert classify_db(tmp_path / "index.db") == "unrecognized"


@pytest.mark.parametrize(
    ("state", "fatal"),
    [("missing", False), ("ok", False), ("older", False), ("newer", True), ("unrecognized", True)],
)
def test_only_newer_and_unrecognized_databases_are_fatal(state, fatal):
    assert is_fatal(state) is fatal


@pytest.mark.parametrize("state", ["newer", "unrecognized"])
def test_due_tracks_is_empty_for_a_fatal_database(clock, state):
    assert due_tracks(_summary(full_sync=2, incremental=3), None, state, now=clock.now()) == frozenset()


@pytest.mark.parametrize("state", ["missing", "older"])
def test_due_tracks_without_a_usable_index_turns_markers_into_full_sync_work(clock, state):
    assert due_tracks(_summary(incremental=1), None, state, now=clock.now()) == {"full_sync"}
    backoff = _idle(full_sync=_failed_track(clock.now(), retry_in=60))
    assert due_tracks(_summary(incremental=1), backoff, state, now=clock.now()) == frozenset()
    assert due_tracks(_summary(), None, state, now=clock.now()) == frozenset()


def test_due_tracks_with_a_usable_index_maps_each_kind_of_work_to_its_own_track(clock):
    now = clock.now()
    assert due_tracks(_summary(incremental=1), None, "ok", now=now) == {"incremental"}
    assert due_tracks(_summary(full_sync=1), None, "ok", now=now) == {"full_sync"}
    assert due_tracks(_summary(full_sync=1, incremental=1), None, "ok", now=now) == {"full_sync", "incremental"}
    assert due_tracks(_summary(), None, "ok", now=now) == frozenset()


def test_due_tracks_only_reports_the_track_that_is_past_its_backoff(clock):
    now = clock.now()
    mixed = _summary(full_sync=1, incremental=1)
    full_blocked = _idle(full_sync=_failed_track(now, retry_in=60))
    incremental_blocked = _idle(incremental=_failed_track(now, retry_in=60))
    assert due_tracks(mixed, full_blocked, "ok", now=now) == {"incremental"}
    assert due_tracks(mixed, incremental_blocked, "ok", now=now) == {"full_sync"}
    assert due_tracks(mixed, full_blocked, "ok", now=now + timedelta(seconds=61)) == {"full_sync", "incremental"}


def test_due_tracks_treats_a_deadline_far_in_the_future_as_due(clock):
    absurd = _idle(full_sync=_failed_track(clock.now(), retry_in=10**8))
    assert due_tracks(_summary(full_sync=1), absurd, "ok", now=clock.now()) == {"full_sync"}


def test_due_tracks_is_empty_while_a_running_writer_has_a_fresh_heartbeat(clock):
    own_processing_request = _summary(full_sync=1, incremental=1, processing=2)
    assert due_tracks(own_processing_request, _running(clock, heartbeat_offset=-5), "ok", now=clock.now()) == frozenset()
    assert due_tracks(own_processing_request, _running(clock), "missing", now=clock.now()) == frozenset()


def test_due_tracks_falls_back_to_the_normal_rules_once_the_running_heartbeat_is_stale(clock):
    stale = _running(clock, heartbeat_offset=-HEARTBEAT_STALE_SECONDS - 1)
    assert due_tracks(_summary(full_sync=1, processing=1), stale, "ok", now=clock.now()) == {"full_sync"}
    assert due_tracks(_summary(full_sync=1, incremental=1), stale, "ok", now=clock.now()) == {"full_sync", "incremental"}


@pytest.mark.parametrize(
    ("offset_seconds", "expected"),
    [
        (-HEARTBEAT_STALE_SECONDS, frozenset()),
        (-HEARTBEAT_STALE_SECONDS - 0.000001, frozenset({"full_sync"})),
        (HEARTBEAT_STALE_SECONDS, frozenset()),
        (HEARTBEAT_STALE_SECONDS + 0.000001, frozenset({"full_sync"})),
    ],
)
def test_due_tracks_uses_the_same_inclusive_heartbeat_boundary_as_observe(clock, offset_seconds, expected):
    status = _running(clock, heartbeat_offset=offset_seconds)
    assert due_tracks(_summary(full_sync=1, processing=1), status, "ok", now=clock.now()) == expected


def _foreign_wal_with_minimal_meta(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE meta (schema_version INTEGER)")
    conn.execute("INSERT INTO meta VALUES (?)", (schema.SCHEMA_VERSION,))
    conn.commit()
    conn.close()
    return path


def test_classify_a_foreign_wal_database_with_a_minimal_meta_table_is_unrecognized(tmp_path, dir_snapshot):
    path = _foreign_wal_with_minimal_meta(tmp_path / "db" / "index.db")
    before = dir_snapshot(path.parent)
    assert classify_db(path) == "unrecognized"
    after = dir_snapshot(path.parent)
    assert {name: after[name] for name in before} == before
    assert set(after) - set(before) <= {"index.db-wal", "index.db-shm"}


def test_observe_reports_a_foreign_wal_database_as_unavailable_without_raising(runtime_config, layout, clock):
    _foreign_wal_with_minimal_meta(runtime_config.local.db_path)
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("unavailable", "schema_mismatch")


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_classify_with_an_unsearchable_parent_directory_is_unrecognized_never_missing(tmp_path):
    parent = tmp_path / "locked"
    parent.mkdir()
    (parent / "index.db").write_bytes(b"x")
    parent.chmod(0)
    try:
        assert classify_db(parent / "index.db") == "unrecognized"
    finally:
        parent.chmod(0o700)


def test_classify_a_path_below_a_regular_file_is_missing(tmp_path):
    (tmp_path / "file").write_bytes(b"x")
    assert classify_db(tmp_path / "file" / "index.db") == "missing"


def test_missing_database_is_unavailable_no_index(runtime_config, layout, clock):
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason, obs.status_generation) == ("unavailable", "no_index", None)


def test_unrecognized_older_and_newer_databases_are_unavailable(runtime_config, layout, clock, make_db):
    db_path = runtime_config.local.db_path
    make_db(db_path, journal_mode="DELETE")
    assert _observe(runtime_config, layout, clock).reason == "schema_mismatch"
    db_path.unlink()
    make_db(db_path, schema_version=schema.SCHEMA_VERSION - 1)
    assert _observe(runtime_config, layout, clock).reason == "schema_mismatch"
    db_path.unlink()
    make_db(db_path, schema_version=schema.SCHEMA_VERSION + 1)
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("unavailable", "schema_newer")


def test_unavailable_wins_over_every_status_file_condition(runtime_config, layout, clock):
    layout.status.write_text("{broken")
    assert _observe(runtime_config, layout, clock).state == "unavailable"
    write_status(layout, _running(clock))
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.status_generation) == ("unavailable", 3)


def test_corrupt_status_is_failed_status_corrupt_and_the_file_is_not_touched(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    layout.status.write_bytes(b"{truncated")
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason, obs.status_generation) == ("failed", "status_corrupt", None)
    assert layout.status.read_bytes() == b"{truncated"


def test_corrupt_status_wins_over_running_and_pending_work(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    _marker(layout, clock)
    layout.status.write_text("[]")
    assert _observe(runtime_config, layout, clock).reason == "status_corrupt"


def test_running_with_a_fresh_heartbeat_is_running(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    write_status(layout, _running(clock, heartbeat_offset=-5))
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason, obs.status_generation) == ("running", None, 3)


@pytest.mark.parametrize(
    ("offset_seconds", "expected_state"),
    [
        (-HEARTBEAT_STALE_SECONDS, "running"),
        (-HEARTBEAT_STALE_SECONDS - 0.000001, "failed"),
        (HEARTBEAT_STALE_SECONDS, "running"),
        (HEARTBEAT_STALE_SECONDS + 0.000001, "failed"),
    ],
)
def test_heartbeat_boundary_is_inclusive_in_both_time_directions(
    runtime_config, layout, clock, make_db, offset_seconds, expected_state,
):
    _ok_db(runtime_config, make_db)
    write_status(layout, _running(clock, heartbeat_offset=offset_seconds))
    obs = _observe(runtime_config, layout, clock)
    assert obs.state == expected_state
    assert obs.reason == ("stale_worker" if expected_state == "failed" else None)


def test_a_fresh_running_status_wins_over_recorded_failures_and_pending_work(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    _marker(layout, clock)
    write_status(layout, dataclasses.replace(_running(clock), full_sync=_failed()))
    assert _observe(runtime_config, layout, clock).state == "running"


@pytest.mark.parametrize("result", ["failed", "partial"])
def test_full_sync_failure_or_partial_is_failed(runtime_config, layout, clock, make_db, result):
    _ok_db(runtime_config, make_db)
    write_status(layout, _idle(full_sync=_failed(result), incremental=_failed(result)))
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("failed", "full_sync_failed")


@pytest.mark.parametrize("result", ["failed", "partial"])
def test_incremental_failure_or_partial_is_failed(runtime_config, layout, clock, make_db, result):
    _ok_db(runtime_config, make_db)
    write_status(layout, _idle(incremental=_failed(result)))
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("failed", "incremental_failed")


def test_completed_with_errors_is_not_a_failure(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    write_status(layout, _idle(full_sync=TrackState("completed_with_errors", 0, None, None, None, ())))
    assert _observe(runtime_config, layout, clock).state == "clean"


def test_recorded_failures_win_over_pending_work(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    _marker(layout, clock)
    write_status(layout, _idle(incremental=_failed()))
    assert _observe(runtime_config, layout, clock).reason == "incremental_failed"


def test_pending_marker_is_requested_dirty_markers(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    _marker(layout, clock)
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("requested", "dirty_markers")


def test_pending_request_or_corrupt_file_is_requested_reconcile_request(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    (layout.dirty_dir / f"{marker_key(Path('/w/bad'))}.json").write_bytes(b"{broken")
    assert _observe(runtime_config, layout, clock).reason == "reconcile_request"
    (layout.dirty_dir / f"{marker_key(Path('/w/bad'))}.json").unlink()
    create_request(layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("requested", "reconcile_request")


def test_leftover_processing_files_count_as_pending_work(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    _marker(layout, clock)
    claim(
        layout, new_run_id(clock), claim_requests=True, full_scope=True, sources=None,
        allow_rebuild=True, claim_markers=True, unknown=(),
    )
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("requested", "dirty_markers")


def test_a_dot_prefixed_entry_in_processing_is_not_pending_work(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    (layout.processing_dir / ".DS_Store").write_bytes(b"\x00")
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("clean", None)


def test_a_database_that_never_completed_a_clean_reconcile_is_requested(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db, last_clean_generation=None)
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("requested", "never_reconciled")


def test_everything_in_order_is_clean(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    assert _observe(runtime_config, layout, clock).state == "clean"
    write_status(layout, dataclasses.replace(StatusFile.initial(), status_generation=9))
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason, obs.status_generation) == ("clean", None, 9)


def test_a_heartbeat_update_does_not_change_the_generation_or_the_notice_key(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    write_status(layout, _running(clock))
    first = _observe(runtime_config, layout, clock)
    clock.advance(5)
    write_status(layout, _running(clock))
    second = _observe(runtime_config, layout, clock)
    assert first == second
    assert notice_key(first) == notice_key(second) == (3, "running", None)


def test_notice_key_changes_when_a_running_worker_is_observed_as_stale(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    write_status(layout, _running(clock))
    running_key = notice_key(_observe(runtime_config, layout, clock))
    clock.advance(HEARTBEAT_STALE_SECONDS + 1)
    stale = _observe(runtime_config, layout, clock)
    assert notice_key(stale) == (3, "failed", "stale_worker") != running_key


def test_a_long_sleep_looks_stale_until_the_worker_heartbeats_again(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    write_status(layout, _running(clock))
    clock.advance(8 * 3600)
    assert _observe(runtime_config, layout, clock).reason == "stale_worker"
    write_status(layout, _running(clock))
    assert _observe(runtime_config, layout, clock).state == "running"


def test_observe_changes_nothing_in_the_state_dir(runtime_config, tmp_path, layout, clock, make_db, dir_snapshot):
    config = dataclasses.replace(
        runtime_config, local=dataclasses.replace(runtime_config.local, db_path=tmp_path / "db" / "index.db"),
    )
    make_db(config.local.db_path, last_clean_generation=1)
    _marker(layout, clock)
    (layout.dirty_dir / f"{marker_key(Path('/w/bad'))}.json").write_bytes(b"{broken")
    create_request(layout, operation="rebuild", scope="all", sources=(), reasons=("x",), clock=clock)
    write_status(layout, _running(clock))
    state_before = dir_snapshot(layout.root)
    db_before = dir_snapshot(config.local.db_path.parent)
    for _ in range(2):
        observe(config, layout, clock=clock)
    assert dir_snapshot(layout.root) == state_before
    db_after = dir_snapshot(config.local.db_path.parent)
    assert {name: db_after[name] for name in db_before} == db_before
    assert set(db_after) - set(db_before) <= {"index.db-wal", "index.db-shm"}


def test_observe_does_not_create_a_missing_state_dir(runtime_config, tmp_path, make_db, clock):
    config = dataclasses.replace(
        runtime_config, local=dataclasses.replace(runtime_config.local, db_path=tmp_path / "db" / "index.db"),
    )
    make_db(config.local.db_path, last_clean_generation=1)
    layout = StateLayout(config.local.state_dir)
    assert observe(config, layout, clock=clock).state == "clean"
    assert not config.local.state_dir.exists()


def test_observe_neither_waits_for_nor_takes_the_writer_or_guard_lock(runtime_config, layout, clock, make_db):
    _ok_db(runtime_config, make_db)
    results = []
    with WriterLock(layout.writer_lock):
        with open(layout.wake_lock, "a+") as guard:
            fcntl.flock(guard.fileno(), fcntl.LOCK_EX)
            worker = threading.Thread(target=lambda: results.append(_observe(runtime_config, layout, clock)))
            worker.start()
            worker.join(timeout=10)
            assert not worker.is_alive()
    assert results[0].state == "clean"


def test_with_the_database_inside_state_dir_only_that_databases_sidecars_may_appear(
    runtime_config, layout, clock, make_db, dir_snapshot,
):
    db_path = make_db(runtime_config.local.db_path, last_clean_generation=1)
    assert db_path.parent == layout.root
    _marker(layout, clock)
    create_request(layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    write_status(layout, _running(clock))
    before = dir_snapshot(layout.root)
    for _ in range(2):
        _observe(runtime_config, layout, clock)
    after = dir_snapshot(layout.root)
    assert {name: after[name] for name in before} == before
    assert set(after) - set(before) <= {"index.db-wal", "index.db-shm"}
    assert before["index.db"] == after["index.db"]
    assert before["status.json"] == after["status.json"]
    assert not any((layout.root / name).exists() for name in ("wake.token", "wake.lock", "writer.lock"))


@pytest.mark.parametrize("kind", ["foreign_sqlite", "non_wal"])
def test_with_an_unrecognized_database_inside_state_dir_nothing_at_all_appears(
    runtime_config, layout, clock, make_db, dir_snapshot, kind,
):
    db_path = runtime_config.local.db_path
    _foreign_sqlite(db_path) if kind == "foreign_sqlite" else make_db(db_path, journal_mode="DELETE")
    write_status(layout, dataclasses.replace(StatusFile.initial(), status_generation=2))
    before = dir_snapshot(layout.root)
    obs = _observe(runtime_config, layout, clock)
    assert (obs.state, obs.reason) == ("unavailable", "schema_mismatch")
    assert dir_snapshot(layout.root) == before
