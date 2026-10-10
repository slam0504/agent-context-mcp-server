"""A status.json that was read but cannot be parsed is repaired by the next writer, before
anything else and without charging a track; one that cannot be read at all is never touched
(spec 6.7, C24)."""
import errno
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.observe import notice_key, observe
from agent_context.runtime.pending import claim, create_request, new_run_id
from agent_context.runtime.status import StatusFile, TrackState, read_status, write_status
from agent_context.store import sync


def _run(project, spawner, clock, kind="worker", **kwargs):
    return run_writer(project.load(), RunRequest(kind, **kwargs), spawner=spawner, clock=clock)


def _build(project):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()


def _corrupt(project):
    project.layout.status.write_text("{not json", encoding="utf-8")


def _log(project):
    return (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")


def _fail_status_reads(monkeypatch, code):
    real = Path.read_bytes

    def read_bytes(self):
        if self.name == "status.json":
            raise OSError(code, "injected")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)


@pytest.fixture
def forbid_cores(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("the sync core must not run")

    for name in ("rebuild_locked", "reconcile_locked", "index_marker_paths_locked"):
        monkeypatch.setattr(coordinator, name, forbidden)


def test_a_corrupt_status_is_repaired_even_when_there_is_nothing_to_do(project, spawner, clock):
    _build(project)
    _corrupt(project)

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("succeeded", None)
    assert result.launch is None and spawner.calls == []
    assert read_status(project.layout) == StatusFile.rebuilt(clock.now())
    log = _log(project)
    assert "attempting to rebuild" in log
    assert "cannot parse" in log and "JSONDecodeError" in log
    assert "was rebuilt from the initial state; its previous backoff information could not be kept" in log


@pytest.mark.parametrize("step", ["recover_orphans", "classify_db", "pending_summary", "claim"])
def test_the_repair_is_on_disk_before_any_other_step_of_the_run(project, spawner, clock, monkeypatch, step):
    _build(project)
    _corrupt(project)
    seen = []
    real = getattr(coordinator, step)

    def spy(*args, **kwargs):
        seen.append(read_status(project.layout))
        return real(*args, **kwargs)

    monkeypatch.setattr(coordinator, step, spy)

    _run(project, spawner, clock)

    assert seen and seen[0] == StatusFile.rebuilt(clock.now())


def test_the_repair_charges_neither_track_and_later_transitions_count_up_from_the_new_seed(
    project, spawner, clock, monkeypatch, run_result,
):
    _build(project)
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    _corrupt(project)
    seed = StatusFile.rebuilt(clock.now()).status_generation
    monkeypatch.setattr(coordinator, "reconcile_locked", lambda *a, **k: run_result("failed", "transaction_failed"))

    first = _run(project, spawner, clock)

    assert first.outcome == "failed"
    status = read_status(project.layout)
    assert status.full_sync.consecutive_failures == 1
    assert status.incremental == TrackState.initial()
    assert status.status_generation == seed + 2

    clock.advance(31)
    second = _run(project, spawner, clock)

    assert second.outcome == "failed"
    status = read_status(project.layout)
    assert status.full_sync.consecutive_failures == 2
    assert status.status_generation == seed + 4


def test_a_rebuild_does_not_restart_from_a_small_generation_and_gives_a_different_notice_key(
    project, spawner, clock, monkeypatch, run_result,
):
    _build(project)
    config = project.load()
    monkeypatch.setattr(coordinator, "reconcile_locked", lambda *a, **k: run_result("failed", "transaction_failed"))
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    _run(project, spawner, clock)
    before = notice_key(observe(config, project.layout, clock=clock))
    assert before == (2, "failed", "full_sync_failed")

    _corrupt(project)
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    _run(project, spawner, clock)
    after = notice_key(observe(config, project.layout, clock=clock))

    assert after[1:] == before[1:]
    assert after[0] == StatusFile.rebuilt(clock.now()).status_generation + 2
    assert after[0] > 10**15
    assert after != before


def test_a_corrupt_status_is_repaired_by_a_manual_writer_on_a_fatal_index_without_charging_anyone(
    project, spawner, clock, make_db,
):
    make_db(project.db_path, schema_version=999)
    project.layout.ensure_dirs()
    _corrupt(project)

    result = _run(project, spawner, clock, "manual_index")

    assert (result.outcome, result.reason_code) == ("deferred", "schema_newer")
    assert read_status(project.layout) == StatusFile.rebuilt(clock.now())


def test_a_manual_reconcile_on_a_fatal_index_repairs_first_and_then_charges_its_own_failure(
    project, spawner, clock, make_db,
):
    make_db(project.db_path, schema_version=999)
    project.layout.ensure_dirs()
    _corrupt(project)

    result = _run(project, spawner, clock, "manual_reconcile")

    assert (result.outcome, result.reason_code) == ("failed", "schema_newer")
    status = read_status(project.layout)
    assert status.status_generation == StatusFile.rebuilt(clock.now()).status_generation + 2
    assert status.full_sync.consecutive_failures == 1 and status.incremental == TrackState.initial()


@pytest.mark.parametrize("code", [errno.EIO, errno.EACCES])
def test_a_status_that_cannot_be_read_is_never_overwritten(project, spawner, clock, monkeypatch, code, forbid_cores):
    _build(project)
    failure = TrackState("failed", 4, clock.now() + timedelta(seconds=400), "transaction_failed", "boom", ())
    write_status(project.layout, replace(StatusFile.initial(), full_sync=failure))
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    before = project.layout.status.read_bytes()
    writes = []
    real_write = coordinator.write_status
    monkeypatch.setattr(coordinator, "write_status", lambda layout, status: (writes.append(status), real_write(layout, status)))

    with monkeypatch.context() as patch:
        _fail_status_reads(patch, code)
        result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_io_failed", None)
    assert writes == []
    assert project.layout.status.read_bytes() == before


def test_when_the_repair_cannot_be_written_nothing_runs_and_nothing_pending_moves(
    project, spawner, clock, put_marker, monkeypatch, dir_snapshot, forbid_cores,
):
    _build(project)
    project.write_doc("b.md")
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    put_marker(project.layout, project.canonical("b.md"))
    claim(
        project.layout, new_run_id(clock), claim_requests=True, full_scope=True, sources=None, allow_rebuild=True,
        claim_markers=True, unknown=(),
    )
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("y",), clock=clock)
    put_marker(project.layout, project.canonical("a.md"))
    _corrupt(project)
    before = {
        name: dir_snapshot(directory)
        for name, directory in (
            ("dirty", project.layout.dirty_dir), ("requests", project.layout.requests_pending_dir),
            ("processing", project.layout.processing_dir),
        )
    }

    def no_space(layout, status):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(coordinator, "write_status", no_space)

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_write_failed", "initial")
    assert result.launch is None and spawner.calls == []
    assert project.layout.status.read_text(encoding="utf-8") == "{not json"
    log = _log(project)
    assert "status.json is corrupt, attempting to rebuild" in log and "cannot write the repaired status" in log
    assert "was rebuilt" not in log and "could not be kept" not in log
    assert before == {
        "dirty": dir_snapshot(project.layout.dirty_dir), "requests": dir_snapshot(project.layout.requests_pending_dir),
        "processing": dir_snapshot(project.layout.processing_dir),
    }
    assert len(before["processing"]) == 2 and len(before["dirty"]) == 1 and len(before["requests"]) == 1

    monkeypatch.undo()
    recovered = _run(project, spawner, clock)

    assert recovered.outcome == "succeeded"
    assert read_status(project.layout).status_generation > StatusFile.rebuilt(clock.now()).status_generation
