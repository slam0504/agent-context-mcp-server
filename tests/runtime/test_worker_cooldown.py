"""T1 (spec 6.4, 6.6): a detached worker whose outcome could not be recorded durably leaves a
wake cooldown, so consecutive hooks do not spawn a worker per hook against a state directory
that keeps failing. Only the detached worker does this; no track is touched."""
import errno
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import CoordinatorResult, RunRequest, run_writer, state_not_recorded
from agent_context.runtime.launch import wake_if_pending
from agent_context.runtime.pending import create_request, pending_summary
from agent_context.runtime.status import StatusFile, TrackState, read_status, write_status
from agent_context.runtime.wake import read_token, try_launch
from agent_context.runtime.worker import worker_main
from agent_context.store import sync


def _log(project):
    path = project.layout.logs_dir / "worker.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _io_error(*args, **kwargs):
    raise OSError(errno.EIO, "I/O error")


def _arrange(project, clock):
    """An index, and a reconcile request waiting: every hook has a reason to wake a worker."""
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)


def _start(project, spawner, clock):
    assert try_launch(project.layout, project.load().local.wake, spawner, clock=clock) == "spawned"
    return spawner.calls[-1]


def _work(project, token_id, spawner, clock):
    return worker_main(project.config_dir, project.local_config, token_id, project.state_dir, clock=clock, spawner=spawner)


# --- the four ways a run can fail to leave its outcome behind -------------------------------------

def _fault_repair_write(monkeypatch, project):
    project.layout.status.write_text("{broken", encoding="utf-8")

    def no_space(layout, status):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(coordinator, "write_status", no_space)


def _fault_writer_lock(monkeypatch, project):
    class BrokenLock:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            raise OSError(errno.EIO, "I/O error")

        def __exit__(self, *exc_info):
            return None

    monkeypatch.setattr(coordinator, "WriterLock", BrokenLock)


def _fault_status_read(monkeypatch, project):
    real = Path.read_bytes

    def read_bytes(self):
        if self.name == "status.json":
            raise OSError(errno.EIO, "I/O error")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)


def _fault_claim(monkeypatch, project):
    monkeypatch.setattr(coordinator, "claim", _io_error)


def _fault_disposition(monkeypatch, project):
    real_unlink = Path.unlink

    def unlink(self, missing_ok=False):
        if "--request--" in self.name:
            raise PermissionError(errno.EACCES, "Permission denied")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)


FAULTS = [
    pytest.param(_fault_repair_write, id="repair-write"),
    pytest.param(_fault_writer_lock, id="writer-lock"),
    pytest.param(_fault_status_read, id="status-read"),
    pytest.param(_fault_claim, id="claim"),
    pytest.param(_fault_disposition, id="disposition-rename"),
]


@pytest.mark.parametrize("fault", FAULTS)
def test_consecutive_hooks_within_the_cooldown_do_not_spawn_and_the_cooldown_expires_like_a_token(
    project, spawner, clock, monkeypatch, fault,
):
    _arrange(project, clock)
    original = _start(project, spawner, clock)
    fault(monkeypatch, project)

    assert _work(project, original, spawner, clock) == 0

    cooldown = read_token(project.layout)
    assert cooldown is not None and cooldown.cooldown is True and cooldown.token_id != original
    log = _log(project)
    assert "attempting a wake cooldown of 60s" in log and "wake cooldown of 60s installed" in log
    config = project.load()
    for _ in range(3):
        assert wake_if_pending(config, spawner=spawner, clock=clock) == "cooldown"
        clock.advance(10)
    assert spawner.calls == [original]

    clock.set(cooldown.created_at + timedelta(seconds=60))
    assert wake_if_pending(config, spawner=spawner, clock=clock) == "cooldown"
    assert spawner.calls == [original]

    clock.set(cooldown.created_at + timedelta(seconds=60, microseconds=1))
    assert wake_if_pending(config, spawner=spawner, clock=clock) == "spawned"
    replacement = read_token(project.layout)
    assert replacement.cooldown is False and replacement.token_id == spawner.calls[-1] != cooldown.token_id

    monkeypatch.undo()
    assert _work(project, replacement.token_id, spawner, clock) == 0

    assert read_token(project.layout) is None
    summary = pending_summary(project.layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.processing) == (0, 0, 0)
    assert read_status(project.layout).state == "idle"


def test_the_original_workers_cleanup_does_not_delete_the_cooldown(project, spawner, clock, monkeypatch):
    _arrange(project, clock)
    original = _start(project, spawner, clock)
    _fault_writer_lock(monkeypatch, project)
    assert read_token(project.layout).token_id == original

    _work(project, original, spawner, clock)

    token = read_token(project.layout)
    assert token.cooldown is True and token.token_id != original


def test_a_cooldown_does_not_overwrite_a_valid_token_another_hook_installed_meanwhile(project, spawner, clock, monkeypatch):
    _arrange(project, clock)
    original = _start(project, spawner, clock)
    wake = project.load().local.wake
    others = []

    def another_hook_then_fail(layout, *, current_run_id):
        # The worker has given up its own token by now, so a hook is free to start another worker.
        assert try_launch(layout, wake, others.append, clock=clock) == "spawned"
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(coordinator, "recover_orphans", another_hook_then_fail)

    _work(project, original, spawner, clock)

    token = read_token(project.layout)
    assert token.token_id == others[0] and token.cooldown is False
    log = _log(project)
    assert "is still live" in log and "attempting a wake cooldown" in log and "installed" not in log


def test_a_cooldown_changes_no_track(project, spawner, clock, monkeypatch):
    _arrange(project, clock)
    failure = TrackState("failed", 3, clock.now() + timedelta(seconds=100), "transaction_failed", "boom", ())
    write_status(project.layout, replace(StatusFile.initial(), status_generation=7, full_sync=failure))
    before = project.layout.status.read_bytes()
    original = _start(project, spawner, clock)
    monkeypatch.setattr(coordinator, "recover_orphans", _io_error)

    _work(project, original, spawner, clock)

    assert read_token(project.layout).cooldown is True
    assert project.layout.status.read_bytes() == before


def test_a_cooldown_that_cannot_be_written_is_only_logged(project, spawner, clock, monkeypatch):
    _arrange(project, clock)
    project.layout.wake_token.mkdir()
    monkeypatch.setattr(coordinator, "recover_orphans", _io_error)

    assert _work(project, "no-such-token", spawner, clock) == 0

    log = _log(project)
    assert "attempting a wake cooldown" in log and "cannot install a cooldown" in log and "installed" not in log
    assert spawner.calls == [] and project.layout.wake_token.is_dir()


def test_a_manual_command_reports_its_failure_and_installs_no_cooldown(project, spawner, clock, monkeypatch):
    _arrange(project, clock)
    monkeypatch.setattr(coordinator, "recover_orphans", _io_error)

    for kind in ("manual_reconcile", "manual_rebuild", "manual_index"):
        result = run_writer(project.load(), RunRequest(kind), spawner=spawner, clock=clock)
        assert (result.outcome, result.reason_code) == ("failed", "state_io_failed")
        assert read_token(project.layout) is None
    assert spawner.calls == []


def test_a_worker_that_recorded_its_outcome_leaves_no_token_and_no_cooldown(project, spawner, clock):
    _arrange(project, clock)
    original = _start(project, spawner, clock)

    _work(project, original, spawner, clock)

    assert read_token(project.layout) is None
    assert "cooldown" not in _log(project)


@pytest.mark.parametrize(
    ("reason", "status_write_failed", "disposition_failed", "expected"),
    [
        ("state_io_failed", None, False, True),
        ("state_write_failed", "initial", False, True),
        (None, "final", False, True),
        (None, None, True, True),
        ("lock_busy", None, False, False),
        ("internal_error", None, False, False),
        ("schema_newer", None, False, False),
        ("backoff", None, False, False),
        (None, None, False, False),
    ],
)
def test_the_cooldown_is_for_runs_whose_state_could_not_be_recorded_and_nothing_else(
    reason, status_write_failed, disposition_failed, expected,
):
    result = CoordinatorResult("failed", reason, None, None, None, None, status_write_failed, disposition_failed)

    assert state_not_recorded(result) is expected
