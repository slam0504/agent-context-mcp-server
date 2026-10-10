"""A real detached worker, started through spawn_detached by an intermediary process that
exits at once. This only shows ordinary POSIX behaviour -- new session, no inherited pipes,
survives its parent. It is NOT evidence about Claude Code's hook environment (C13)."""
import os
import re
import subprocess
import sys
import time

from agent_context.runtime.wake import read_token, try_launch
from agent_context.store.lock import WriterLock

_INTERMEDIARY = """
import os, sys
from pathlib import Path
from agent_context.runtime.statefiles import StateLayout
from agent_context.runtime.worker import spawn_detached

layout = StateLayout(Path(sys.argv[1]))
spawn = spawn_detached(("--config-dir", sys.argv[2], "--local-config", sys.argv[3]), layout)
spawn(sys.argv[4])
print("intermediary-sid", os.getsid(0), flush=True)
os._exit(0)
"""


def _start_intermediary(project, token_id, child_env):
    return subprocess.Popen(
        [sys.executable, "-c", _INTERMEDIARY, str(project.state_dir), str(project.config_dir), str(project.local_config), token_id],
        env=child_env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )


def _wait_for(predicate, *, timeout=90.0, what):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def _prepare(project, spawner, clock, put_marker):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))
    assert try_launch(project.layout, project.load().local.wake, spawner, clock=clock) == "spawned"
    return spawner.calls[0]


def test_a_worker_started_by_a_process_that_exits_right_away_still_finishes_the_work_in_its_own_session(
    project, spawner, clock, put_marker, child_env,
):
    token_id = _prepare(project, spawner, clock, put_marker)

    intermediary = _start_intermediary(project, token_id, child_env)
    stdout, stderr = intermediary.communicate(timeout=60)
    assert intermediary.returncode == 0, stderr

    _wait_for(
        lambda: project.db_path.exists() and read_token(project.layout) is None and not list(project.layout.dirty_dir.iterdir())
        and not list(project.layout.processing_dir.iterdir()),
        what="the detached worker to build the index and clear the pending work",
    )
    log = (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")
    [(pid, sid)] = re.findall(rf"pid=(\d+) worker started token={token_id} sid=(\d+)", log)
    assert pid == sid, "start_new_session makes the worker a session leader"
    assert int(sid) != os.getsid(0)


def test_the_worker_does_not_hold_the_intermediarys_stdout_or_stderr_pipes(make_project, spawner, clock, put_marker, child_env):
    project = make_project(wake={"lock_wait_seconds": 15})
    token_id = _prepare(project, spawner, clock, put_marker)

    with WriterLock(project.layout.writer_lock):
        started = time.monotonic()
        intermediary = _start_intermediary(project, token_id, child_env)
        intermediary.communicate(timeout=60)
        elapsed = time.monotonic() - started
        # The worker is now blocked on the lock we hold for up to 15 s. Had it inherited the
        # pipes, communicate() would not have returned before it gave up.
        assert elapsed < 12
        assert not project.db_path.exists()

    _wait_for(lambda: project.db_path.exists() and read_token(project.layout) is None, what="the worker to take the lock and finish")
