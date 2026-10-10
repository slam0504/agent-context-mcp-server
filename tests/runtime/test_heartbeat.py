"""The heartbeat thread (C3): it covers both stages, never moves status_generation, and is
stopped and joined before the final idle status is written."""
import threading
import time
from datetime import datetime, timedelta, timezone

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.pending import create_request, new_marker, write_marker
from agent_context.runtime.status import read_status
from agent_context.store import sync


class TickingClock:
    """Every reading is one second later than the previous one, from any thread."""

    def __init__(self) -> None:
        self._now = datetime(2026, 10, 8, tzinfo=timezone.utc)
        self._mutex = threading.Lock()

    def now(self) -> datetime:
        with self._mutex:
            self._now += timedelta(seconds=1)
            return self._now


def _prepare(project, clock):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    write_marker(project.layout, new_marker(project.canonical("a.md"), reason="x", tool=None, clock=clock))


def _wait_for_a_new_heartbeat(layout, *, timeout=60.0):
    first = read_status(layout)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = read_status(layout)
        if current.heartbeat_at > first.heartbeat_at:
            return first, current
        time.sleep(0.005)
    raise AssertionError("the heartbeat never advanced")


def test_the_heartbeat_advances_during_both_stages_and_the_generation_moves_only_twice(project, spawner, monkeypatch, run_result):
    clock = TickingClock()
    _prepare(project, clock)
    monkeypatch.setattr(coordinator, "HEARTBEAT_INTERVAL_SECONDS", 0.01)
    observed = {}

    def slow_reconcile(config, lease, *, sources=None):
        observed["full"] = _wait_for_a_new_heartbeat(project.layout)
        return run_result("succeeded")

    def slow_markers(config, lease, paths):
        observed["marker"] = _wait_for_a_new_heartbeat(project.layout)
        return sync.MarkerPathsResult(run_result("succeeded"), frozenset(paths), frozenset(), {})

    monkeypatch.setattr(coordinator, "reconcile_locked", slow_reconcile)
    monkeypatch.setattr(coordinator, "index_marker_paths_locked", slow_markers)

    result = run_writer(project.load(), RunRequest("worker"), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded"
    for stage in ("full", "marker"):
        before, after = observed[stage]
        assert before.state == after.state == "running"
        assert after.heartbeat_at > before.heartbeat_at
        assert before.status_generation == after.status_generation == 1
    final = read_status(project.layout)
    assert (final.state, final.status_generation, final.heartbeat_at) == ("idle", 2, None)
    assert not [thread for thread in threading.enumerate() if thread.name == coordinator.HEARTBEAT_THREAD_NAME]


def test_a_heartbeat_that_is_about_to_write_cannot_overwrite_the_final_idle_status(project, spawner, clock, monkeypatch, run_result):
    _prepare(project, clock)
    monkeypatch.setattr(coordinator, "HEARTBEAT_INTERVAL_SECONDS", 0.005)
    about_to_write = threading.Event()
    release = threading.Event()
    heartbeat_done = threading.Event()
    events: list[str] = []
    real_write = coordinator._StatusWriter.write

    def write(self, status):
        if threading.current_thread().name == coordinator.HEARTBEAT_THREAD_NAME:
            events.append("heartbeat-begins")
            about_to_write.set()
            # Only a safety net so a broken implementation cannot hang the suite. A correct
            # coordinator is blocked in join() until this write has finished; a broken one
            # writes idle first and is overwritten here.
            release.wait(timeout=1.0)
            real_write(self, status)
            events.append("heartbeat-ends")
            heartbeat_done.set()
        else:
            if status.state == "idle":
                events.append("final-write")
            real_write(self, status)

    def reconcile_once_the_heartbeat_is_about_to_write(config, lease, *, sources=None):
        assert about_to_write.wait(timeout=60)
        return run_result("succeeded")

    monkeypatch.setattr(coordinator._StatusWriter, "write", write)
    monkeypatch.setattr(coordinator, "reconcile_locked", reconcile_once_the_heartbeat_is_about_to_write)

    run_writer(project.load(), RunRequest("worker"), spawner=spawner, clock=clock)
    assert heartbeat_done.wait(timeout=30)

    assert events.index("heartbeat-ends") < events.index("final-write")
    assert read_status(project.layout).state == "idle"


def test_a_failing_heartbeat_write_is_logged_and_does_not_fail_the_run(project, spawner, clock, monkeypatch, run_result):
    _prepare(project, clock)
    monkeypatch.setattr(coordinator, "HEARTBEAT_INTERVAL_SECONDS", 0.005)
    failed = threading.Event()
    real_write = coordinator.write_status

    def write(layout, status):
        if threading.current_thread().name == coordinator.HEARTBEAT_THREAD_NAME:
            failed.set()
            raise OSError("disk full")
        real_write(layout, status)

    def reconcile(config, lease, *, sources=None):
        assert failed.wait(timeout=60)
        return run_result("succeeded")

    monkeypatch.setattr(coordinator, "write_status", write)
    monkeypatch.setattr(coordinator, "reconcile_locked", reconcile)

    result = run_writer(project.load(), RunRequest("worker"), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded"
    assert "heartbeat write failed" in (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")
    assert read_status(project.layout).state == "idle"
