"""An exception the sync core did not turn into a result (final review I1): the run is
charged like any failed stage, the status goes back to idle with a reason, the claims are
restored, the traceback reaches the worker log and the caller still gets a result."""
import threading
from dataclasses import replace
from datetime import timedelta

import pytest

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.observe import due_tracks
from agent_context.runtime.pending import create_request, pending_summary
from agent_context.runtime.status import TrackState, read_status
from agent_context.runtime.worklog import LOG_NAME
from agent_context.store import sync


def _run(project, spawner, clock, kind="worker", **kwargs):
    return run_writer(project.load(), RunRequest(kind, **kwargs), spawner=spawner, clock=clock)


def _build(project):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()


def _request(project, clock):
    project.layout.ensure_dirs()
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)


def _names(directory):
    return sorted(path.name for path in directory.iterdir())


def _log(project):
    return (project.layout.logs_dir / LOG_NAME).read_text(encoding="utf-8")


def _raising(message="boom"):
    def raiser(*args, **kwargs):
        raise RuntimeError(message)

    return raiser


def _assert_charged_once(project, clock, track):
    status = read_status(project.layout)
    assert status.state == "idle" and status.heartbeat_at is None
    state = getattr(status, track)
    assert state.consecutive_failures == 1
    assert state.last_result == "failed" and state.last_reason_code == "internal_error"
    assert state.next_retry_after == clock.now() + timedelta(seconds=30)
    return status


def test_a_core_that_raises_is_a_charged_failure_not_a_stuck_running_status(project, spawner, clock, monkeypatch):
    _build(project)
    _request(project, clock)
    monkeypatch.setattr(coordinator, "reconcile_locked", _raising("boom"))

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("failed", "internal_error")
    assert result.status_write_failed is None and result.disposition_failed is False
    assert "RuntimeError" in result.message and "boom" in result.message
    status = _assert_charged_once(project, clock, "full_sync")
    assert status.incremental == TrackState.initial()
    assert result.next_retry_after == clock.now() + timedelta(seconds=30)
    assert len(_names(project.layout.requests_pending_dir)) == 1
    assert _names(project.layout.processing_dir) == []
    log = _log(project)
    assert "Traceback" in log and "RuntimeError: boom" in log
    assert result.launch is None and spawner.calls == []
    assert [t for t in threading.enumerate() if t.name == coordinator.HEARTBEAT_THREAD_NAME] == []


def test_the_failed_track_is_in_backoff_so_no_trigger_wakes_a_worker_for_it(project, spawner, clock, monkeypatch):
    _build(project)
    _request(project, clock)
    monkeypatch.setattr(coordinator, "reconcile_locked", _raising())
    _run(project, spawner, clock)

    summary = pending_summary(project.layout)
    clock.advance(10)
    assert due_tracks(summary, read_status(project.layout), "ok", now=clock.now()) == set()
    clock.advance(61)
    assert due_tracks(summary, read_status(project.layout), "ok", now=clock.now()) == {"full_sync"}


def test_a_second_failure_doubles_the_backoff(project, spawner, clock, monkeypatch):
    _build(project)
    _request(project, clock)
    monkeypatch.setattr(coordinator, "reconcile_locked", _raising())
    _run(project, spawner, clock)
    clock.advance(31)

    _run(project, spawner, clock)

    full = read_status(project.layout).full_sync
    assert full.consecutive_failures == 2 and full.next_retry_after == clock.now() + timedelta(seconds=60)


def test_the_real_missing_parent_directory_reproduction_is_charged_and_backs_off(project, spawner, clock):
    project.write_doc("a.md")
    config = project.load()
    broken = replace(config, local=replace(config.local, db_path=project.root / "no-such-dir" / "index.db"))
    project.layout.ensure_dirs()
    _request(project, clock)

    result = run_writer(broken, RunRequest("worker"), spawner=spawner, clock=clock)

    assert (result.outcome, result.reason_code) == ("failed", "internal_error")
    _assert_charged_once(project, clock, "full_sync")
    assert len(_names(project.layout.requests_pending_dir)) == 1
    assert _names(project.layout.processing_dir) == []
    assert spawner.calls == []
    assert "Traceback" in _log(project)

    clock.advance(10)
    inside_backoff = run_writer(broken, RunRequest("worker"), spawner=spawner, clock=clock)
    assert inside_backoff.outcome == "deferred" and inside_backoff.reason_code == "backoff"
    assert read_status(project.layout).full_sync.consecutive_failures == 1


def test_an_incremental_core_that_raises_charges_the_incremental_track(project, spawner, clock, put_marker, monkeypatch):
    _build(project)
    put_marker(project.layout, project.canonical("a.md"))
    monkeypatch.setattr(coordinator, "index_marker_paths_locked", _raising("marker boom"))

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("failed", "internal_error")
    status = _assert_charged_once(project, clock, "incremental")
    assert status.full_sync == TrackState.initial()
    assert len(_names(project.layout.dirty_dir)) == 1
    assert _names(project.layout.processing_dir) == []
    assert "RuntimeError: marker boom" in _log(project)
    assert spawner.calls == []


def test_a_full_sync_that_raises_does_not_stop_the_marker_stage_on_a_usable_index(project, spawner, clock, put_marker, monkeypatch):
    _build(project)
    _request(project, clock)
    put_marker(project.layout, project.canonical("a.md"))
    monkeypatch.setattr(coordinator, "reconcile_locked", _raising())

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("failed", "internal_error")
    status = read_status(project.layout)
    assert status.full_sync.consecutive_failures == 1 and status.full_sync.last_reason_code == "internal_error"
    assert status.incremental.last_result == "succeeded"
    assert len(_names(project.layout.requests_pending_dir)) == 1
    assert _names(project.layout.dirty_dir) == []


def test_an_exception_message_that_cannot_be_encoded_still_lets_the_final_status_be_written(project, spawner, clock, monkeypatch):
    _build(project)
    _request(project, clock)
    monkeypatch.setattr(coordinator, "reconcile_locked", _raising("bad path /tmp/\udcff"))

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "internal_error", None)
    _assert_charged_once(project, clock, "full_sync")


class RaisingWrites:
    """Makes write_status raise `error` for the chosen kind of write (never in the heartbeat)."""

    def __init__(self, monkeypatch, error, *, when):
        self.real = coordinator.write_status
        self.error, self.when, self.failed = error, when, 0
        monkeypatch.setattr(coordinator, "write_status", self._write)

    def _write(self, layout, status):
        if threading.current_thread().name != coordinator.HEARTBEAT_THREAD_NAME and self.when(status):
            self.failed += 1
            raise self.error
        self.real(layout, status)


@pytest.mark.parametrize(
    "error", [UnicodeEncodeError("utf-8", "\udcff", 0, 1, "surrogates not allowed"), ValueError("not an OSError")],
)
def test_a_status_write_that_raises_something_other_than_oserror_is_a_failed_initial_write(project, spawner, clock, monkeypatch, error):
    _build(project)
    _request(project, clock)
    failing = RaisingWrites(monkeypatch, error, when=lambda status: status.state == "running")

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_write_failed", "initial")
    assert failing.failed == 1 and spawner.calls == []
    assert len(_names(project.layout.processing_dir)) == 1


def test_a_final_status_write_that_raises_something_other_than_oserror_keeps_the_core_result(project, spawner, clock, monkeypatch):
    _build(project)
    project.write_doc("b.md")
    _request(project, clock)
    failing = RaisingWrites(monkeypatch, ValueError("not an OSError"), when=lambda status: status.state == "idle")

    result = _run(project, spawner, clock)

    assert (result.outcome, result.status_write_failed) == ("succeeded", "final")
    assert failing.failed == 1 and result.launch is None and spawner.calls == []
    assert len(_names(project.layout.processing_dir)) == 1


def test_a_fatal_index_charge_survives_a_status_write_that_raises_something_other_than_oserror(project, spawner, clock, monkeypatch, make_db):
    make_db(project.db_path, schema_version=999)
    project.layout.ensure_dirs()
    _request(project, clock)
    RaisingWrites(monkeypatch, ValueError("not an OSError"), when=lambda status: status.state == "running")

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code, result.status_write_failed) == ("failed", "state_write_failed", "initial")
    assert spawner.calls == []


# --- a failed result whose text cannot be encoded (code review P1-2) -----------------------

_LONE_SURROGATE_MESSAGE = "bad \ud800 text \u4e2d\u6587 \U0001f600"


def test_a_failed_result_with_a_surrogate_in_its_message_still_ends_idle_and_charged(project, spawner, clock, monkeypatch, run_result):
    _build(project)
    _request(project, clock)
    failed = run_result(
        "failed", "transaction_failed", clean=False, message=_LONE_SURROGATE_MESSAGE, failed_sources=("approved-memory\udc80",),
    )
    monkeypatch.setattr(coordinator, "reconcile_locked", lambda *args, **kwargs: failed)

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("failed", "transaction_failed")
    assert result.status_write_failed is None and result.disposition_failed is False
    status = read_status(project.layout)
    assert status.state == "idle" and status.heartbeat_at is None
    assert status.full_sync.consecutive_failures == 1 and status.full_sync.last_result == "failed"
    assert status.full_sync.next_retry_after == clock.now() + timedelta(seconds=30)
    assert result.next_retry_after == clock.now() + timedelta(seconds=30)
    assert status.full_sync.last_message == "bad \ufffd text \u4e2d\u6587 \U0001f600"
    assert status.full_sync.failed_sources == ("approved-memory\ufffd",)
    assert status.incremental == TrackState.initial()
    assert len(_names(project.layout.requests_pending_dir)) == 1
    assert _names(project.layout.processing_dir) == []


def test_an_incremental_failure_with_a_surrogate_message_is_charged_to_the_incremental_track(project, spawner, clock, put_marker, monkeypatch, run_result):
    from agent_context.store.sync import MarkerPathsResult

    _build(project)
    put_marker(project.layout, project.canonical("a.md"))
    failed = run_result("failed", "transaction_failed", clean=False, message=_LONE_SURROGATE_MESSAGE)
    monkeypatch.setattr(
        coordinator, "index_marker_paths_locked",
        lambda config, lease, paths: MarkerPathsResult(failed, frozenset(), frozenset(paths), {}),
    )

    result = _run(project, spawner, clock)

    assert result.outcome == "failed" and result.status_write_failed is None
    status = read_status(project.layout)
    assert status.state == "idle"
    assert status.incremental.consecutive_failures == 1
    assert status.incremental.next_retry_after == clock.now() + timedelta(seconds=30)
    assert status.incremental.last_message == "bad \ufffd text \u4e2d\u6587 \U0001f600"
    assert len(_names(project.layout.dirty_dir)) == 1 and _names(project.layout.processing_dir) == []
