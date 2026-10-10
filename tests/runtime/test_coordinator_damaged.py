"""Damaged and leftover state files (C8) and the mixed marker cases of the claim matrix
(C21): the coordinator never crashes, never drops a file silently, and only deletes what a
completed run covers."""
import os
from dataclasses import replace
from datetime import timedelta

import pytest

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.pending import claim, create_request, new_request_id, new_run_id
from agent_context.runtime.status import StatusFile, TrackState, read_status, write_status
from agent_context.store import sync


def _run(project, spawner, clock, kind="worker", **kwargs):
    return run_writer(project.load(), RunRequest(kind, **kwargs), spawner=spawner, clock=clock)


def _build(project):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()


def _names(project):
    layout = project.layout
    return {
        "dirty": sorted(path.name for path in layout.dirty_dir.iterdir()),
        "requests": sorted(path.name for path in layout.requests_pending_dir.iterdir()),
        "processing": sorted(path.name for path in layout.processing_dir.iterdir()),
    }


def _corrupt_marker(project, key="a" * 64):
    project.layout.ensure_dirs()
    path = project.layout.dirty_dir / f"{key}.json"
    path.write_text("{this is not a marker", encoding="utf-8")
    return path


def _corrupt_request(project, clock):
    project.layout.ensure_dirs()
    path = project.layout.requests_pending_dir / f"{new_request_id(clock)}.yaml"
    path.write_text("operation: [unterminated", encoding="utf-8")
    return path


def _unknown_processing(project):
    project.layout.ensure_dirs()
    path = project.layout.processing_dir / "left-by-hand.txt"
    path.write_text("not a protocol file name", encoding="utf-8")
    return path


class Spy:
    def __init__(self, monkeypatch):
        self.calls: list[str] = []
        self.fail: dict[str, object] = {}
        real = {
            "rebuild": coordinator.rebuild_locked, "reconcile": coordinator.reconcile_locked,
            "marker": coordinator.index_marker_paths_locked,
        }

        def rebuild(config, lease):
            self.calls.append("rebuild")
            return self.fail.get("rebuild") or real["rebuild"](config, lease)

        def reconcile(config, lease, *, sources=None, skip_unknown_sources=False):
            self.calls.append("reconcile" if sources is None else "reconcile:sources")
            return self.fail.get("reconcile") or real["reconcile"](
                config, lease, sources=sources, skip_unknown_sources=skip_unknown_sources,
            )

        def marker(config, lease, paths):
            self.calls.append("marker")
            return real["marker"](config, lease, paths)

        monkeypatch.setattr(coordinator, "rebuild_locked", rebuild)
        monkeypatch.setattr(coordinator, "reconcile_locked", reconcile)
        monkeypatch.setattr(coordinator, "index_marker_paths_locked", marker)


@pytest.fixture
def spy(monkeypatch):
    return Spy(monkeypatch)


def test_a_corrupt_status_file_is_rebuilt_from_the_initial_state_and_logged(project, spawner, clock):
    _build(project)
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    project.layout.status.write_text("{not json", encoding="utf-8")

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded"
    status = read_status(project.layout)
    seed = StatusFile.rebuilt(clock.now()).status_generation
    assert (status.state, status.status_generation, status.full_sync.last_result) == ("idle", seed + 2, "succeeded")
    assert "status.json is corrupt" in (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")


@pytest.mark.skipif(os.geteuid() == 0, reason="file permissions do not bind root")
def test_an_unreadable_status_file_is_not_replaced_so_the_backoff_survives(project, spawner, clock, spy):
    _build(project)
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    failure = TrackState("failed", 4, clock.now() + timedelta(seconds=400), "transaction_failed", "boom", ())
    write_status(project.layout, replace(StatusFile.initial(), full_sync=failure))
    before = project.layout.status.read_bytes()
    project.layout.status.chmod(0o000)
    try:
        result = _run(project, spawner, clock)
    finally:
        project.layout.status.chmod(0o600)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_io_failed", None)
    assert spy.calls == []
    assert project.layout.status.read_bytes() == before
    assert len(_names(project)["requests"]) == 1 and _names(project)["processing"] == []
    assert result.launch is None and spawner.calls == []


def _stat_snapshot(project):
    """Name, size and mtime of every protocol file (the log is the one thing a failed run may add to)."""
    root = project.state_dir
    return {
        str(path.relative_to(root)): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.name.startswith("index.db") and "logs" not in path.relative_to(root).parts
    }


@pytest.mark.skipif(os.geteuid() == 0, reason="file permissions do not bind root")
def test_an_unreadable_status_file_leaves_a_dead_writers_leftovers_where_they_are(project, spawner, clock, spy, put_marker):
    project.write_doc("a.md")
    project.write_doc("b.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("b.md"))
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    write_status(project.layout, replace(StatusFile.initial(), status_generation=7))
    claim(
        project.layout, new_run_id(clock), claim_requests=True, full_scope=True, sources=None, allow_rebuild=True,
        claim_markers=True, unknown=(),
    )
    before = _stat_snapshot(project)
    assert len(_names(project)["processing"]) == 2
    project.layout.status.chmod(0o000)
    try:
        result = _run(project, spawner, clock)
    finally:
        project.layout.status.chmod(0o600)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_io_failed", None)
    assert result.launch is None and spawner.calls == [] and spy.calls == []
    assert _stat_snapshot(project) == before
    assert len(_names(project)["processing"]) == 2
    assert _names(project)["dirty"] == [] and _names(project)["requests"] == []


def test_a_corrupt_request_becomes_a_rebuild_and_is_deleted_only_when_it_succeeds(project, spawner, clock, spy):
    _build(project)
    corrupt = _corrupt_request(project, clock)

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded" and spy.calls == ["rebuild"]
    assert not corrupt.exists() and _names(project) == {"dirty": [], "requests": [], "processing": []}


def test_a_corrupt_request_goes_back_to_pending_when_the_rebuild_fails(project, spawner, clock, spy, run_result):
    _build(project)
    corrupt = _corrupt_request(project, clock)
    spy.fail["rebuild"] = run_result("failed", "transaction_failed", clean=False)

    result = _run(project, spawner, clock)

    assert result.outcome == "failed"
    assert corrupt.exists() and _names(project)["processing"] == []
    assert read_status(project.layout).full_sync.consecutive_failures == 1


def test_an_unknown_processing_file_is_rebuilt_over_and_deleted_on_success_kept_on_failure(project, spawner, clock, spy, run_result):
    _build(project)
    unknown = _unknown_processing(project)
    spy.fail["rebuild"] = run_result("failed", "incomplete_run", clean=False)

    failed = _run(project, spawner, clock)

    assert failed.outcome == "failed" and unknown.exists()
    spy.fail.clear()
    clock.advance(31)

    succeeded = _run(project, spawner, clock)

    assert succeeded.outcome == "succeeded" and not unknown.exists()
    assert spy.calls == ["rebuild", "rebuild"]


def test_a_corrupt_marker_alone_makes_a_full_scope_reconcile_and_is_deleted_on_success(project, spawner, clock, spy):
    _build(project)
    corrupt = _corrupt_marker(project)

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded" and spy.calls == ["reconcile"]
    assert not corrupt.exists()


def test_a_corrupt_marker_goes_back_to_dirty_when_the_full_sync_fails(project, spawner, clock, spy, run_result):
    _build(project)
    corrupt = _corrupt_marker(project)
    spy.fail["reconcile"] = run_result("partial", None, clean=False, failed_sources=("approved-memory",))

    result = _run(project, spawner, clock)

    assert result.outcome == "partial"
    assert corrupt.exists() and _names(project)["processing"] == []
    assert read_status(project.layout).full_sync.consecutive_failures == 1


def test_a_corrupt_marker_is_not_completed_by_a_source_scoped_reconcile(project, spawner, clock, spy):
    _build(project)
    corrupt = _corrupt_marker(project)

    result = _run(project, spawner, clock, "manual_reconcile", sources=("approved-memory",))

    assert result.outcome == "succeeded" and spy.calls == ["reconcile:sources"]
    assert corrupt.exists()


def test_with_good_and_corrupt_markers_and_only_full_sync_due_the_corrupt_one_is_cleared_and_the_good_one_waits(
    project, spawner, clock, spy, put_marker,
):
    _build(project)
    corrupt = _corrupt_marker(project)
    put_marker(project.layout, project.canonical("a.md"))
    write_status(
        project.layout,
        replace(StatusFile.initial(), incremental=TrackState("failed", 1, clock.now() + timedelta(seconds=90), "x", None, ())),
    )

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded"
    assert spy.calls == ["reconcile"]
    assert not corrupt.exists()
    assert len(_names(project)["dirty"]) == 1 and _names(project)["processing"] == []


def test_with_good_and_corrupt_markers_and_only_incremental_due_only_the_good_one_runs(project, spawner, clock, spy, put_marker):
    _build(project)
    corrupt = _corrupt_marker(project)
    put_marker(project.layout, project.canonical("a.md"))
    write_status(
        project.layout,
        replace(StatusFile.initial(), full_sync=TrackState("failed", 1, clock.now() + timedelta(seconds=90), "x", None, ())),
    )

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded"
    assert spy.calls == ["marker"]
    assert corrupt.exists()
    assert _names(project)["dirty"] == [corrupt.name] and _names(project)["processing"] == []


def test_manual_index_never_claims_a_corrupt_request_or_an_unknown_file_but_a_worker_does(project, spawner, clock, spy, put_marker):
    _build(project)
    corrupt_request = _corrupt_request(project, clock)
    unknown = _unknown_processing(project)
    put_marker(project.layout, project.canonical("a.md"))

    manual = _run(project, spawner, clock, "manual_index")

    assert manual.outcome == "succeeded" and spy.calls == ["marker"]
    assert corrupt_request.exists() and unknown.exists()

    worker = _run(project, spawner, clock)

    assert worker.outcome == "succeeded" and spy.calls == ["marker", "rebuild"]
    assert not corrupt_request.exists() and not unknown.exists()


def test_files_left_in_processing_by_a_dead_writer_are_put_back_and_handled(project, spawner, clock, spy, put_marker):
    project.write_doc("a.md")
    project.write_doc("b.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("b.md"))
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    claim(
        project.layout, new_run_id(clock), claim_requests=True, full_scope=True, sources=None, allow_rebuild=True,
        claim_markers=True, unknown=(),
    )
    assert len(_names(project)["processing"]) == 2 and _names(project)["dirty"] == []

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded" and spy.calls == ["reconcile", "marker"]
    assert _names(project) == {"dirty": [], "requests": [], "processing": []}


def test_dot_files_in_the_protocol_directories_are_not_work_and_are_left_alone(project, spawner, clock, spy):
    _build(project)
    for directory in (project.layout.dirty_dir, project.layout.requests_pending_dir, project.layout.processing_dir):
        (directory / ".DS_Store").write_bytes(b"finder")

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded" and spy.calls == []
    for directory in (project.layout.dirty_dir, project.layout.requests_pending_dir, project.layout.processing_dir):
        assert (directory / ".DS_Store").read_bytes() == b"finder"
