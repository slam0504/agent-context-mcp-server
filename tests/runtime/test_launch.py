"""The launchers (spec 6.2, 6.9): what they leave on disk, when they wake a worker, and that
nothing a Part A function can raise ever reaches a hook."""
import os
import shutil
import subprocess
import sys
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from agent_context.config.models import ScanRoot
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.launch import (
    launch_post_tool_use,
    launch_session_start,
    prefilter_path,
    record_paths,
    wake_if_pending,
)
from agent_context.runtime.pending import pending_summary
from agent_context.runtime.status import StatusFile, TrackState, read_status, write_status
from agent_context.runtime.wake import read_token
from agent_context.store import schema, sync


@pytest.fixture
def config(project):
    return project.load()


def _launch(config, project, spawner, clock, names=("a.md",), tool="Edit"):
    return launch_post_tool_use(
        config, [project.approved / name for name in names], cwd=project.root, tool=tool, spawner=spawner, clock=clock,
    )


def _build(project):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"


def _markers(project):
    return sorted(path.name for path in project.layout.dirty_dir.iterdir()) if project.layout.dirty_dir.exists() else []


def _requests(project):
    directory = project.layout.requests_pending_dir
    return [yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted(directory.iterdir())] if directory.exists() else []


def _set_status(project, **fields):
    write_status(project.layout, replace(StatusFile.initial(), **fields))


def _backoff(clock, seconds=30):
    return TrackState("failed", 1, clock.now() + timedelta(seconds=seconds), "transaction_failed", "boom", ())


# --- prefilter ------------------------------------------------------------------------------------

def test_prefilter_resolves_relative_paths_against_the_given_cwd(config, project):
    project.write_doc("sub/a.md")

    assert prefilter_path(config, Path("sub/a.md"), project.approved) == project.canonical("sub/a.md")


def test_prefilter_accepts_paths_under_a_source_root_or_a_scan_root_only(config, project, tmp_path):
    scan = tmp_path / "scan"
    scan.mkdir()
    config = replace(config, local=replace(config.local, scan_roots=(ScanRoot("scan", scan, 3, (), False),)))

    assert prefilter_path(config, project.approved / "x.md", tmp_path) is not None
    assert prefilter_path(config, scan / "repo" / "note.md", tmp_path) is not None
    assert prefilter_path(config, tmp_path / "elsewhere" / "x.md", tmp_path) is None
    assert prefilter_path(config, tmp_path / "approved-but-not-really" / "x.md", tmp_path) is None


def test_prefilter_accepts_the_root_itself_and_a_path_that_does_not_exist_yet(config, project):
    assert prefilter_path(config, project.approved, project.root) == project.canonical("")
    assert prefilter_path(config, project.approved / "new" / "deep" / "doc.md", project.root) == project.canonical("new/deep/doc.md")


def test_prefilter_sees_through_a_symlinked_spelling_of_a_root(config, project, tmp_path):
    link = tmp_path / "alias"
    link.symlink_to(project.approved, target_is_directory=True)
    project.write_doc("a.md")

    assert prefilter_path(config, link / "a.md", tmp_path) == project.canonical("a.md")


def test_prefilter_gives_the_same_canonical_path_as_the_sync_core(config, project, tmp_path):
    project.write_doc("a.md")
    link = tmp_path / "alias"
    link.symlink_to(project.approved, target_is_directory=True)
    for raw in (project.approved / "a.md", link / "a.md", project.approved / "missing" / "x.md", link / "missing.md"):
        assert prefilter_path(config, raw, tmp_path) == sync._resolve_target_path(raw, tmp_path)


# --- post tool use ---------------------------------------------------------------------------------

def test_a_usable_index_gets_a_marker_and_one_worker(config, project, spawner, clock):
    _build(project)

    assert _launch(config, project, spawner, clock) == "spawned"

    assert len(_markers(project)) == 1 and _requests(project) == []
    assert spawner.calls == [read_token(project.layout).token_id]
    assert not project.layout.status.exists()


def test_a_second_launch_in_the_same_burst_reuses_the_worker_already_on_its_way(config, project, spawner, clock):
    _build(project)
    _launch(config, project, spawner, clock)

    assert _launch(config, project, spawner, clock, names=("b.md",)) == "already_pending"

    assert len(spawner.calls) == 1 and len(_markers(project)) == 2


def test_the_marker_records_the_canonical_path_the_reason_and_the_tool(config, project, spawner, clock):
    import json

    _build(project)
    _launch(config, project, spawner, clock, tool="MultiEdit")

    [marker_file] = project.layout.dirty_dir.iterdir()
    payload = json.loads(marker_file.read_text(encoding="utf-8"))
    assert payload["path"] == str(project.canonical("a.md"))
    assert (payload["reason"], payload["tool"]) == ("post_tool_use", "MultiEdit")


def test_the_same_file_twice_is_one_marker(config, project, spawner, clock):
    _build(project)
    _launch(config, project, spawner, clock, names=("a.md", "a.md"))
    _launch(config, project, spawner, clock)

    assert len(_markers(project)) == 1


def test_a_path_outside_every_root_leaves_nothing_and_wakes_nobody(config, project, spawner, clock, tmp_path):
    _build(project)

    outcome = launch_post_tool_use(config, [tmp_path / "elsewhere" / "x.md"], cwd=tmp_path, tool="Edit", spawner=spawner, clock=clock)

    assert outcome is None and spawner.calls == [] and _markers(project) == []


def test_without_an_index_the_launcher_leaves_a_marker_and_a_first_build_request_and_charges_nothing(config, project, spawner, clock):
    project.write_doc("a.md")

    assert _launch(config, project, spawner, clock) == "spawned"
    assert _launch(config, project, spawner, clock, names=("b.md",)) == "already_pending"

    [request] = _requests(project)
    assert (request["operation"], request["scope"], request["reasons"]) == ("reconcile", "all", ["no_index"])
    assert len(_markers(project)) == 2
    assert not project.layout.status.exists()


def test_with_an_older_index_the_request_is_a_rebuild(config, project, spawner, clock, make_db):
    project.write_doc("a.md")
    make_db(project.db_path, schema_version=0)

    assert _launch(config, project, spawner, clock) == "spawned"

    [request] = _requests(project)
    assert (request["operation"], request["reasons"]) == ("rebuild", ["schema_mismatch"])


def test_a_worker_started_this_way_builds_the_index_and_then_processes_the_marker(config, project, spawner, clock):
    project.write_doc("a.md")
    _launch(config, project, spawner, clock)
    token_id = spawner.calls[0]

    result = run_writer(config, RunRequest("worker", token_id=token_id), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded" and result.incremental.processed == (("approved-memory", "a.md"),)
    assert summary_is_empty(project)
    assert read_token(project.layout) is None
    assert read_status(project.layout).incremental == TrackState("succeeded", 0, None, None, None, ())


def summary_is_empty(project):
    summary = pending_summary(project.layout)
    return (summary.full_sync_work, summary.incremental_work, summary.processing) == (0, 0, 0)


def _unusable(project, kind):
    project.db_path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "newer":
        import sqlite3

        conn = sqlite3.connect(str(project.db_path))
        conn.execute("PRAGMA journal_mode=WAL")
        schema.create_schema(conn)
        conn.execute("UPDATE meta SET schema_version = ?", (schema.SCHEMA_VERSION + 1,))
        conn.commit()
        conn.close()
    elif kind == "foreign_sqlite":
        import sqlite3

        conn = sqlite3.connect(str(project.db_path))
        conn.execute("CREATE TABLE notes (body TEXT)")
        conn.commit()
        conn.close()
    elif kind == "truncated":
        _unusable(project, "newer")
        project.db_path.write_bytes(project.db_path.read_bytes()[:60])
        for sidecar in project.db_path.parent.glob("index.db-*"):
            sidecar.unlink()
    elif kind == "not_wal":
        import sqlite3

        conn = sqlite3.connect(str(project.db_path))
        conn.execute("PRAGMA journal_mode=DELETE")
        schema.create_schema(conn)
        conn.commit()
        conn.close()
    else:
        raise AssertionError(kind)


FATAL_KINDS = ["newer", "foreign_sqlite", "truncated", "not_wal"]


def _db_files(project):
    return sorted(path.name for path in project.db_path.parent.glob("index.db*"))


@pytest.mark.parametrize("kind", FATAL_KINDS)
def test_a_fatal_index_gets_a_marker_only_no_request_no_worker(config, project, spawner, clock, kind):
    project.write_doc("a.md")
    _unusable(project, kind)
    before = (project.db_path.read_bytes(), project.db_path.stat().st_mtime_ns)

    assert _launch(config, project, spawner, clock) is None

    assert len(_markers(project)) == 1 and _requests(project) == []
    assert spawner.calls == [] and read_token(project.layout) is None
    assert (project.db_path.read_bytes(), project.db_path.stat().st_mtime_ns) == before
    allowed = ["index.db"] if kind != "newer" else None
    if allowed is not None:
        assert _db_files(project) == allowed
    else:
        assert set(_db_files(project)) <= {"index.db", "index.db-wal", "index.db-shm"}


def test_an_incremental_backoff_keeps_the_marker_but_wakes_nobody(config, project, spawner, clock):
    _build(project)
    _set_status(project, incremental=_backoff(clock))

    assert _launch(config, project, spawner, clock) is None
    assert len(_markers(project)) == 1 and spawner.calls == []

    clock.advance(31)
    assert _launch(config, project, spawner, clock) == "spawned"


def test_a_missing_index_follows_the_full_sync_track_so_an_incremental_backoff_does_not_matter(config, project, spawner, clock):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    _set_status(project, incremental=_backoff(clock, 600))

    assert _launch(config, project, spawner, clock) == "spawned"


def test_a_missing_index_waits_for_the_full_sync_backoff_but_still_leaves_its_marker_and_request(config, project, spawner, clock):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    _set_status(project, full_sync=_backoff(clock, 600))

    assert _launch(config, project, spawner, clock) is None

    assert spawner.calls == [] and len(_markers(project)) == 1 and len(_requests(project)) == 1


def test_a_fresh_running_writer_is_left_alone(config, project, spawner, clock):
    _build(project)
    project.layout.ensure_dirs()
    _set_status(project, state="running", run_id="r", operation="reconcile", started_at=clock.now(), heartbeat_at=clock.now())

    assert _launch(config, project, spawner, clock) is None
    assert len(_markers(project)) == 1


_HOLD = """
import sys
from pathlib import Path
from agent_context.store.lock import WriterLock

with WriterLock(Path(sys.argv[1])):
    print("locked", flush=True)
    sys.stdin.read()
"""


def test_a_launcher_never_waits_for_a_writer_that_holds_the_lock(config, project, spawner, clock, child_env):
    _build(project)
    project.layout.ensure_dirs()
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLD, str(project.layout.writer_lock)], env=child_env, text=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        assert holder.stdout.readline().strip() == "locked"
        assert _launch(config, project, spawner, clock) == "spawned"
        assert len(_markers(project)) == 1
    finally:
        holder.communicate(timeout=30)


def test_launchers_print_nothing(config, project, spawner, clock, capfd):
    _build(project)
    spawner.error = RuntimeError("cannot spawn")

    _launch(config, project, spawner, clock)
    launch_session_start(config, spawner=spawner, clock=clock)
    wake_if_pending(config, spawner=spawner, clock=clock)

    captured = capfd.readouterr()
    assert captured.out == "" and captured.err == ""


# --- survival: nothing Part A can raise reaches the hook ---------------------------------------------

@pytest.mark.parametrize("entry", ["post_tool_use", "session_start", "wake_if_pending"])
@pytest.mark.parametrize("error", [OSError("exec failed"), RuntimeError("boom"), ValueError("bad")])
def test_a_spawner_that_raises_gives_spawn_failed_and_leaves_no_token(config, project, spawner, clock, entry, error):
    _build(project)
    project.layout.ensure_dirs()
    spawner.error = error
    if entry == "wake_if_pending":
        record_paths(config, project.layout, [project.approved / "a.md"], cwd=project.root, reason="test", tool=None, clock=clock)

    outcome = {
        "post_tool_use": lambda: _launch(config, project, spawner, clock),
        "session_start": lambda: launch_session_start(config, spawner=spawner, clock=clock),
        "wake_if_pending": lambda: wake_if_pending(config, spawner=spawner, clock=clock),
    }[entry]()

    assert outcome == "spawn_failed"
    assert read_token(project.layout) is None
    assert "spawning the worker" in (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")


def _break_state(project, how):
    layout = project.layout
    layout.ensure_dirs()
    if how == "state_dir_is_a_file":
        shutil.rmtree(layout.root)
        layout.root.write_text("a file where the state directory should be", encoding="utf-8")
    elif how == "state_dir_read_only":
        layout.root.chmod(0o500)
    elif how == "dirty_read_only":
        layout.dirty_dir.chmod(0o500)
    elif how == "dirty_is_a_file":
        shutil.rmtree(layout.dirty_dir)
        layout.dirty_dir.write_text("a file", encoding="utf-8")
    elif how == "dirty_unreadable":
        layout.dirty_dir.chmod(0o000)
    elif how == "requests_unreadable":
        layout.requests_pending_dir.chmod(0o000)
    elif how == "processing_unreadable":
        layout.processing_dir.chmod(0o000)
    elif how == "status_corrupt":
        layout.status.write_text("{not json", encoding="utf-8")
    elif how == "status_unreadable":
        write_status(layout, StatusFile.initial())
        layout.status.chmod(0o000)
    else:
        raise AssertionError(how)


def _restore_state(project):
    for path in (
        project.layout.root, project.layout.dirty_dir, project.layout.requests_pending_dir,
        project.layout.processing_dir, project.layout.status,
    ):
        if path.exists() and not path.is_symlink():
            path.chmod(0o700 if path.is_dir() else 0o600)


BROKEN_STATES = [
    "state_dir_is_a_file", "state_dir_read_only", "dirty_is_a_file", "dirty_read_only", "dirty_unreadable",
    "requests_unreadable", "processing_unreadable", "status_corrupt", "status_unreadable",
]


@pytest.mark.skipif(os.geteuid() == 0, reason="file permissions do not bind root")
@pytest.mark.parametrize("how", BROKEN_STATES)
@pytest.mark.parametrize("entry", ["post_tool_use", "session_start", "wake_if_pending"])
def test_a_launcher_survives_any_broken_state_directory_without_raising_or_printing(config, project, spawner, clock, capfd, entry, how):
    _build(project)
    _break_state(project, how)
    call = {
        "post_tool_use": lambda: _launch(config, project, spawner, clock),
        "session_start": lambda: launch_session_start(config, spawner=spawner, clock=clock),
        "wake_if_pending": lambda: wake_if_pending(config, spawner=spawner, clock=clock),
    }[entry]
    try:
        outcome = call()
    finally:
        _restore_state(project)

    assert outcome in (None, "spawned", "already_pending", "guard_busy", "spawn_failed")
    captured = capfd.readouterr()
    assert captured.out == "" and captured.err == ""


def test_a_corrupt_status_file_counts_as_everything_due_for_a_launcher(config, project, spawner, clock):
    _build(project)
    project.layout.ensure_dirs()
    project.layout.status.write_text("{not json", encoding="utf-8")

    assert _launch(config, project, spawner, clock) == "spawned"


def test_a_path_that_cannot_be_encoded_is_skipped_and_the_others_still_get_markers(config, project, spawner, clock):
    _build(project)
    bad = project.approved / os.fsdecode(b"bad-\xff-name.md")
    nul = project.approved / "nul\x00.md"

    outcome = launch_post_tool_use(
        config, [bad, nul, project.approved / "a.md"], cwd=project.root, tool="Edit", spawner=spawner, clock=clock,
    )

    assert outcome == "spawned" and len(_markers(project)) == 1
    log = (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")
    assert log.count("skipping a path that cannot be recorded") == 2


def test_only_unencodable_paths_means_no_marker_and_no_worker(config, project, spawner, clock, capfd):
    _build(project)
    bad = project.approved / os.fsdecode(b"bad-\xff-name.md")

    assert launch_post_tool_use(config, [bad], cwd=project.root, tool=None, spawner=spawner, clock=clock) is None
    assert _markers(project) == [] and spawner.calls == []
    assert capfd.readouterr() == ("", "")


def test_record_paths_reports_which_canonical_paths_were_written(config, project, clock):
    project.layout.ensure_dirs()
    written = record_paths(
        config, project.layout, [project.approved / "a.md", project.root / "elsewhere.md"], cwd=project.root,
        reason="manual_index", tool=None, clock=clock,
    )
    assert written == [project.canonical("a.md")]


# --- session start -------------------------------------------------------------------------------------

def test_session_start_leaves_a_full_scope_request_and_wakes_a_worker(config, project, spawner, clock):
    _build(project)

    assert launch_session_start(config, spawner=spawner, clock=clock) == "spawned"

    [request] = _requests(project)
    assert (request["operation"], request["scope"], request["sources"], request["reasons"]) == ("reconcile", "all", [], ["session_start"])
    assert len(spawner.calls) == 1


def test_session_start_reasons_are_the_callers(config, project, spawner, clock):
    _build(project)
    launch_session_start(config, reasons=("session_start", "resume"), spawner=spawner, clock=clock)
    assert _requests(project)[0]["reasons"] == ["resume", "session_start"]


def test_session_start_inside_the_full_sync_backoff_still_leaves_its_request(config, project, spawner, clock):
    _build(project)
    _set_status(project, full_sync=_backoff(clock))

    assert launch_session_start(config, spawner=spawner, clock=clock) is None
    assert len(_requests(project)) == 1 and spawner.calls == []


@pytest.mark.parametrize("kind", FATAL_KINDS)
def test_session_start_on_a_fatal_index_keeps_its_request_for_after_the_repair_and_wakes_nobody(config, project, spawner, clock, kind):
    _unusable(project, kind)

    assert launch_session_start(config, spawner=spawner, clock=clock) is None

    assert len(_requests(project)) == 1 and spawner.calls == []


def test_consecutive_session_starts_leave_one_pending_request(config, project, spawner, clock):
    _build(project)

    for _ in range(3):
        launch_session_start(config, spawner=spawner, clock=clock)

    assert len(_requests(project)) == 1


@pytest.mark.parametrize("kind", FATAL_KINDS)
def test_consecutive_session_starts_on_a_fatal_index_leave_one_pending_request(config, project, spawner, clock, kind):
    _unusable(project, kind)

    for _ in range(3):
        assert launch_session_start(config, spawner=spawner, clock=clock) is None

    assert len(_requests(project)) == 1 and spawner.calls == []


def test_session_starts_after_a_create_that_published_the_file_but_failed_leave_one_request(config, project, spawner, clock, monkeypatch):
    from agent_context.runtime import statefiles

    _build(project)
    real_fsync_dir = statefiles.fsync_dir

    def failing_fsync(directory):
        if directory == project.layout.requests_pending_dir:
            raise OSError(5, "simulated directory fsync failure")
        real_fsync_dir(directory)

    monkeypatch.setattr(statefiles, "fsync_dir", failing_fsync)

    assert launch_session_start(config, spawner=spawner, clock=clock) is None  # swallowed after the file was published
    for _ in range(2):
        launch_session_start(config, spawner=spawner, clock=clock)

    assert len(_requests(project)) == 1


def test_session_starts_while_every_spawn_fails_leave_one_pending_request(config, project, spawner, clock):
    _build(project)
    spawner.error = OSError("cannot start a worker")

    for _ in range(3):
        launch_session_start(config, spawner=spawner, clock=clock)

    assert len(_requests(project)) == 1


def test_a_request_held_in_processing_does_not_cover_a_new_session_start(config, project, spawner, clock):
    from agent_context.runtime.pending import create_request, new_run_id

    _build(project)
    project.layout.ensure_dirs()
    held = create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)
    (project.layout.requests_pending_dir / f"{held.request_id}.yaml").rename(
        project.layout.processing_dir / f"{new_run_id(clock)}--request--{held.request_id}.yaml"
    )

    launch_session_start(config, spawner=spawner, clock=clock)

    assert len(_requests(project)) == 1
    assert len(list(project.layout.processing_dir.iterdir())) == 1


def test_a_pending_rebuild_covers_a_session_start(config, project, spawner, clock):
    from agent_context.runtime.pending import create_request

    _build(project)
    project.layout.ensure_dirs()
    create_request(project.layout, operation="rebuild", scope="all", sources=(), reasons=("manual",), clock=clock)

    launch_session_start(config, spawner=spawner, clock=clock)

    [request] = _requests(project)
    assert request["operation"] == "rebuild"


# --- wake_if_pending -----------------------------------------------------------------------------------

def test_wake_if_pending_with_nothing_pending_does_nothing(config, project, spawner, clock):
    _build(project)
    assert wake_if_pending(config, spawner=spawner, clock=clock) is None
    assert spawner.calls == []


def test_wake_if_pending_without_a_state_directory_creates_nothing(config, project, spawner, clock):
    assert wake_if_pending(config, spawner=spawner, clock=clock) is None
    assert not project.state_dir.exists()


def test_wake_if_pending_wakes_a_worker_for_due_work_and_writes_no_files_of_its_own(config, project, spawner, clock, put_marker):
    _build(project)
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))

    assert wake_if_pending(config, spawner=spawner, clock=clock) == "spawned"

    assert len(_markers(project)) == 1 and _requests(project) == []


@pytest.mark.parametrize("kind", FATAL_KINDS)
def test_wake_if_pending_on_a_fatal_index_wakes_nobody(config, project, spawner, clock, put_marker, kind):
    _unusable(project, kind)
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))

    assert wake_if_pending(config, spawner=spawner, clock=clock) is None
    assert spawner.calls == []


def test_wake_if_pending_respects_the_incremental_backoff(config, project, spawner, clock, put_marker):
    _build(project)
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))
    _set_status(project, incremental=_backoff(clock))

    assert wake_if_pending(config, spawner=spawner, clock=clock) is None
    clock.advance(31)
    assert wake_if_pending(config, spawner=spawner, clock=clock) == "spawned"
