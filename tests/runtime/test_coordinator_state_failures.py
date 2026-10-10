"""Write failures in the state directory (C15, C16 R1/R2, focus 7): a DB change that already
committed is never reported as a failure, nothing claimed is lost, and the next writer
recovers every time."""
import os
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.observe import observe
from agent_context.runtime.pending import create_request, pending_summary
from agent_context.runtime.status import read_status
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump


def _run(project, spawner, clock, kind="worker", **kwargs):
    return run_writer(project.load(), RunRequest(kind, **kwargs), spawner=spawner, clock=clock)


def _dump(db_path):
    conn = schema.open_reader(db_path)
    try:
        return canonical_dump(conn)
    finally:
        conn.close()


def _scenario(project, clock, put_marker):
    """An index with a.md; then b.md appears, a reconcile request and a marker for b.md wait."""
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    project.write_doc("b.md")
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    put_marker(project.layout, project.canonical("b.md"))


def _processing(project):
    return sorted(path.name for path in project.layout.processing_dir.iterdir())


def _assert_recovered_like_a_rebuild(project, tmp_path):
    summary = pending_summary(project.layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.processing) == (0, 0, 0)
    reference = sync.rebuild(_clone_config(project, tmp_path / "reference"))
    assert reference.outcome == "succeeded"
    assert _dump(project.db_path) == _dump(tmp_path / "reference" / "index.db")


def _clone_config(project, state_dir: Path):
    config = project.load()
    return replace(config, local=replace(config.local, state_dir=state_dir, db_path=state_dir / "index.db"))


class FailingWrites:
    """Makes write_status raise for the chosen kind of write."""

    def __init__(self, monkeypatch, *, when):
        self.real = coordinator.write_status
        self.when = when
        self.failed = 0
        monkeypatch.setattr(coordinator, "write_status", self._write)

    def _write(self, layout, status):
        if threading.current_thread().name != coordinator.HEARTBEAT_THREAD_NAME and self.when(status):
            self.failed += 1
            raise OSError(28, "No space left on device")
        self.real(layout, status)


@pytest.fixture
def forbid_cores(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("the sync core must not run")

    for name in ("rebuild_locked", "reconcile_locked", "index_marker_paths_locked"):
        monkeypatch.setattr(coordinator, name, forbidden)


def test_r1_when_the_initial_status_cannot_be_written_nothing_runs_and_nothing_is_lost(
    project, spawner, clock, put_marker, monkeypatch, tmp_path, forbid_cores,
):
    _scenario(project, clock, put_marker)
    failing = FailingWrites(monkeypatch, when=lambda status: status.state == "running")

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_write_failed", "initial")
    assert result.full_sync is None and result.incremental is None and result.launch is None
    assert failing.failed == 1 and spawner.calls == []
    assert len(_processing(project)) == 2
    assert not project.layout.status.exists()

    monkeypatch.undo()
    recovered = _run(project, spawner, clock)

    assert recovered.outcome == "succeeded"
    _assert_recovered_like_a_rebuild(project, tmp_path)


def test_r2_when_the_final_status_cannot_be_written_the_core_result_stands_and_the_claims_stay(
    project, spawner, clock, put_marker, monkeypatch, tmp_path,
):
    _scenario(project, clock, put_marker)
    failing = FailingWrites(monkeypatch, when=lambda status: status.state == "idle")
    real_reconcile = coordinator.reconcile_locked

    def reconcile_during_a_long_pause(config, lease, *, sources=None):
        # By the time the run ends the leftover `running` status looks abandoned, which is
        # exactly when a re-check would be tempted to start a worker.
        clock.advance(61)
        return real_reconcile(config, lease, sources=sources)

    monkeypatch.setattr(coordinator, "reconcile_locked", reconcile_during_a_long_pause)

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded"
    assert result.status_write_failed == "final" and result.disposition_failed is False
    assert result.launch is None and spawner.calls == []
    assert len(_processing(project)) == 2
    assert ["a.md", "b.md"] == sorted(doc["relative_path"] for doc in _dump(project.db_path)["documents"])
    assert read_status(project.layout).state == "running"
    stale = observe(project.load(), project.layout, clock=clock)
    assert (stale.state, stale.reason) == ("failed", "stale_worker")

    monkeypatch.undo()
    recovered = _run(project, spawner, clock)

    assert recovered.outcome == "succeeded"
    assert read_status(project.layout).state == "idle"
    _assert_recovered_like_a_rebuild(project, tmp_path)


def test_r2_when_a_disposition_fails_midway_the_applied_ones_stay_and_the_rest_wait_in_processing(
    project, spawner, clock, put_marker, monkeypatch, tmp_path,
):
    _scenario(project, clock, put_marker)
    real_unlink = Path.unlink

    def unlink(self, missing_ok=False):
        if "--request--" in self.name:
            raise PermissionError(13, "Permission denied")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded"
    assert result.disposition_failed is True and result.status_write_failed is None
    assert result.launch is None and spawner.calls == []
    names = _processing(project)
    assert len(names) == 1 and "--request--" in names[0]
    assert not list(project.layout.dirty_dir.iterdir())
    assert "applying dispositions failed" in (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")

    monkeypatch.undo()
    recovered = _run(project, spawner, clock)

    assert recovered.outcome == "succeeded"
    _assert_recovered_like_a_rebuild(project, tmp_path)


@pytest.mark.skipif(os.geteuid() == 0, reason="directory permissions do not bind root")
def test_a_state_directory_that_cannot_be_written_fails_the_manual_command_quietly(project, spawner, clock, forbid_cores):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    project.layout.requests_pending_dir.chmod(0o500)
    try:
        result = _run(project, spawner, clock, "manual_rebuild")
    finally:
        project.layout.requests_pending_dir.chmod(0o700)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_io_failed", None)
    assert result.launch is None and spawner.calls == []
    assert not project.db_path.exists()


def test_a_state_directory_path_that_is_a_file_fails_the_manual_command_quietly(project, spawner, clock, forbid_cores):
    project.state_dir.write_text("not a directory", encoding="utf-8")

    result = _run(project, spawner, clock, "manual_reconcile")

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_io_failed", None)
    assert result.launch is None and spawner.calls == []


@pytest.mark.skipif(os.geteuid() == 0, reason="directory permissions do not bind root")
def test_a_writer_lock_that_cannot_be_opened_is_a_state_io_failure(project, spawner, clock, forbid_cores):
    project.layout.ensure_dirs()
    project.layout.root.chmod(0o500)
    try:
        result = _run(project, spawner, clock)
    finally:
        project.layout.root.chmod(0o700)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_io_failed", None)
    assert result.launch is None and spawner.calls == []


@pytest.mark.skipif(os.geteuid() == 0, reason="directory permissions do not bind root")
def test_a_pending_directory_that_cannot_be_listed_fails_a_worker_without_touching_anything(project, spawner, clock, forbid_cores):
    project.layout.ensure_dirs()
    project.layout.dirty_dir.chmod(0o000)
    try:
        result = _run(project, spawner, clock)
    finally:
        project.layout.dirty_dir.chmod(0o700)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_io_failed", None)
    assert result.launch is None and spawner.calls == []
