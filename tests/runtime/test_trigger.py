"""wake_if_due: the one wake decision every automatic trigger shares (C21)."""
import os
from dataclasses import replace
from datetime import timedelta

import pytest

from agent_context.runtime.pending import create_request
from agent_context.runtime.status import StatusFile, TrackState, write_status
from agent_context.runtime.trigger import wake_if_due
from agent_context.runtime.wake import read_token
from agent_context.store import sync


@pytest.fixture
def config(project):
    return project.load()


def _request(layout, clock):
    create_request(layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)


def _build_index(project):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"


def test_nothing_pending_means_nothing_to_wake(config, project, spawner, clock):
    _build_index(project)
    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    assert spawner.calls == []


def test_a_due_request_starts_one_worker(config, project, spawner, clock):
    _build_index(project)
    project.layout.ensure_dirs()
    _request(project.layout, clock)

    assert wake_if_due(config, project.layout, spawner, clock=clock) == "spawned"
    assert spawner.calls == [read_token(project.layout).token_id]


def test_a_request_inside_the_full_sync_backoff_waits(config, project, spawner, clock):
    _build_index(project)
    project.layout.ensure_dirs()
    _request(project.layout, clock)
    failing = TrackState("failed", 1, clock.now() + timedelta(seconds=30), "transaction_failed", None, ())
    write_status(project.layout, replace(StatusFile.initial(), full_sync=failing))

    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    clock.advance(31)
    assert wake_if_due(config, project.layout, spawner, clock=clock) == "spawned"


def test_a_corrupt_status_file_counts_as_everything_due(config, project, spawner, clock):
    _build_index(project)
    project.layout.ensure_dirs()
    _request(project.layout, clock)
    project.layout.status.write_text("{broken", encoding="utf-8")

    assert wake_if_due(config, project.layout, spawner, clock=clock) == "spawned"


def test_a_fatal_database_never_wakes_a_worker(config, project, spawner, clock, make_db):
    make_db(project.db_path, schema_version=999)
    project.layout.ensure_dirs()
    _request(project.layout, clock)

    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    assert spawner.calls == []


def test_a_running_writer_with_a_fresh_heartbeat_is_not_woken_for(config, project, spawner, clock):
    _build_index(project)
    project.layout.ensure_dirs()
    _request(project.layout, clock)
    running = replace(StatusFile.initial(), state="running", heartbeat_at=clock.now(), started_at=clock.now(), run_id="r")
    write_status(project.layout, running)

    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    clock.advance(61)
    assert wake_if_due(config, project.layout, spawner, clock=clock) == "spawned"


def test_a_failed_spawn_is_logged_through_the_given_logger(config, project, spawner, clock):
    _build_index(project)
    project.layout.ensure_dirs()
    _request(project.layout, clock)
    spawner.error = OSError("exec failed")
    lines: list[str] = []

    assert wake_if_due(config, project.layout, spawner, clock=clock, log=lines.append) == "spawn_failed"
    assert any("exec failed" in line for line in lines)


@pytest.mark.skipif(os.geteuid() == 0, reason="directory permissions do not bind root")
def test_an_unreadable_pending_directory_is_reported_and_means_nothing_to_do(config, project, spawner, clock):
    _build_index(project)
    project.layout.ensure_dirs()
    project.layout.dirty_dir.chmod(0o000)
    lines: list[str] = []
    try:
        assert wake_if_due(config, project.layout, spawner, clock=clock, log=lines.append) is None
    finally:
        project.layout.dirty_dir.chmod(0o700)
    assert len(lines) == 1 and "cannot inspect pending work" in lines[0]
    assert spawner.calls == []


def test_a_launch_that_cannot_touch_the_wake_lock_is_logged_and_means_no_launch(config, project, spawner, clock):
    _build_index(project)
    project.layout.ensure_dirs()
    _request(project.layout, clock)
    project.layout.wake_lock.unlink(missing_ok=True)
    project.layout.wake_lock.mkdir()
    lines: list[str] = []

    assert wake_if_due(config, project.layout, spawner, clock=clock, log=lines.append) is None
    assert len(lines) == 1 and "cannot launch a worker" in lines[0]
    assert spawner.calls == []


def test_only_oserror_from_the_launch_is_absorbed(config, project, spawner, clock, monkeypatch):
    from agent_context.runtime import trigger

    _build_index(project)
    project.layout.ensure_dirs()
    _request(project.layout, clock)

    def boom(*args, **kwargs):
        raise RuntimeError("a bug, not an I/O problem")

    monkeypatch.setattr(trigger, "try_launch", boom)
    with pytest.raises(RuntimeError):
        wake_if_due(config, project.layout, spawner, clock=clock)


@pytest.fixture
def census_calls(monkeypatch):
    """Counts the pending censuses (a YAML parse per request) wake_if_due takes."""
    from agent_context.runtime import trigger

    calls: list[object] = []
    real = trigger.pending_summary

    def counting(layout):
        calls.append(layout)
        return real(layout)

    monkeypatch.setattr(trigger, "pending_summary", counting)
    return calls


def test_a_fatal_database_is_decided_before_the_pending_census(config, project, spawner, clock, make_db, census_calls):
    make_db(project.db_path, schema_version=999)
    project.layout.ensure_dirs()
    _request(project.layout, clock)

    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    assert census_calls == []


def test_a_fresh_running_heartbeat_is_decided_before_the_pending_census(config, project, spawner, clock, census_calls):
    _build_index(project)
    project.layout.ensure_dirs()
    _request(project.layout, clock)
    running = replace(StatusFile.initial(), state="running", heartbeat_at=clock.now(), started_at=clock.now(), run_id="r")
    write_status(project.layout, running)

    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    assert census_calls == []

    clock.advance(61)
    assert wake_if_due(config, project.layout, spawner, clock=clock) == "spawned"
    assert len(census_calls) == 1


def test_a_usable_index_with_no_running_writer_still_takes_the_census(config, project, spawner, clock, census_calls):
    _build_index(project)
    project.layout.ensure_dirs()

    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    assert len(census_calls) == 1
