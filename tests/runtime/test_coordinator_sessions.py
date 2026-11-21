"""A finished full sync prunes expired hook session markers; a prune failure or a failed sync
changes nothing else (Plan 4 Task 2)."""
import os
from datetime import timedelta

from agent_context.hooks.sessions import claim_hint, session_dir
from agent_context.hooks.shadowlog import shadow_dir
from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.status import read_status
from agent_context.runtime.worklog import LOG_NAME
from agent_context.store import sync
from tests.runtime.test_coordinator import cores  # noqa: F401


def _expired_session(project, clock):
    claim = claim_hint(project.layout, "old", "k")
    assert claim is not None
    claim.keep()
    directory = session_dir(project.layout, "old")
    old = (clock.now() - timedelta(days=8)).timestamp()
    for path in (directory / "hints" / "k.seen", directory / "hints", directory):
        os.utime(path, (old, old))
    return directory


def _run(project, spawner, clock, kind="manual_rebuild"):
    return run_writer(project.load(), RunRequest(kind), spawner=spawner, clock=clock)


def test_successful_reconcile_prunes_expired_sessions(project, spawner, clock):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    directory = _expired_session(project, clock)
    fresh = claim_hint(project.layout, "fresh", "k")
    assert fresh is not None
    fresh.keep()
    stamp = clock.now().timestamp()
    os.utime(session_dir(project.layout, "fresh"), (stamp, stamp))

    result = _run(project, spawner, clock, "manual_reconcile")

    assert result.outcome == "succeeded"
    assert not directory.exists()
    assert session_dir(project.layout, "fresh").is_dir()
    assert read_status(project.layout).state == "idle"


def test_prune_failure_is_logged_and_does_not_change_outcome(project, spawner, clock, monkeypatch):
    project.write_doc("a.md")

    def boom(layout, *, now):
        raise RuntimeError("prune exploded")

    monkeypatch.setattr(coordinator, "prune_sessions", boom)

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("succeeded", None)
    status = read_status(project.layout)
    assert status.state == "idle" and status.full_sync.last_result == "succeeded"
    assert status.full_sync.consecutive_failures == 0
    log = (project.layout.logs_dir / LOG_NAME).read_text(encoding="utf-8")
    assert "pruning session markers failed" in log and "prune exploded" in log


def test_failed_full_sync_does_not_prune(project, spawner, clock, cores, run_result):  # noqa: F811
    project.write_doc("a.md")
    directory = _expired_session(project, clock)
    cores.rebuild_result = run_result("failed", "transaction_failed", clean=False, generation=None)

    result = _run(project, spawner, clock)

    assert result.outcome == "failed"
    assert directory.is_dir()


def test_successful_reconcile_prunes_old_shadow_logs(project, spawner, clock):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    directory = shadow_dir(project.layout)
    directory.mkdir(parents=True)
    today = clock.now().date()
    old = directory / f"shadow-{today - timedelta(days=15):%Y%m%d}.jsonl"
    fresh = directory / f"shadow-{today - timedelta(days=1):%Y%m%d}.jsonl"
    for path in (old, fresh):
        path.write_text("{}\n", encoding="utf-8")

    result = _run(project, spawner, clock, "manual_reconcile")

    assert result.outcome == "succeeded"
    assert not old.exists()
    assert fresh.exists()


def test_shadow_prune_failure_is_logged_and_does_not_change_outcome(project, spawner, clock, monkeypatch):
    project.write_doc("a.md")

    def boom(layout, *, now):
        raise RuntimeError("shadow prune exploded")

    monkeypatch.setattr(coordinator, "prune_shadow_logs", boom)

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("succeeded", None)
    status = read_status(project.layout)
    assert status.state == "idle" and status.full_sync.last_result == "succeeded"
    assert status.full_sync.consecutive_failures == 0
    log = (project.layout.logs_dir / LOG_NAME).read_text(encoding="utf-8")
    assert "pruning shadow logs failed" in log and "shadow prune exploded" in log
