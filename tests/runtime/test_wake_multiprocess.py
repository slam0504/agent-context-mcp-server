import subprocess
import sys
import time
from dataclasses import replace

from agent_context.config.models import WakeSettings
from agent_context.runtime.statefiles import SYSTEM_CLOCK
from agent_context.runtime.wake import read_token, release_own_token, try_launch

_HOLD_GUARD = """
import fcntl, sys, time
handle = open(sys.argv[1], "a+")
fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
print("locked", flush=True)
time.sleep(float(sys.argv[2]))
"""

_LAUNCH = """
import os, sys, time
from pathlib import Path
from agent_context.config.models import WakeSettings
from agent_context.runtime.statefiles import SYSTEM_CLOCK, StateLayout
from agent_context.runtime.wake import try_launch

layout = StateLayout(Path(sys.argv[1]))
counter = Path(sys.argv[2])
start_at = float(sys.argv[3])

def spawner(token_id):
    fd = os.open(counter, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
    os.write(fd, (token_id + "\\n").encode())
    os.close(fd)

while time.time() < start_at:
    pass
print(try_launch(layout, WakeSettings(guard_wait_ms=5000), spawner, clock=SYSTEM_CLOCK), flush=True)
"""


def _spawn(script, child_env, *args):
    return subprocess.Popen(
        [sys.executable, "-c", script, *map(str, args)],
        env=child_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )


def _hold_guard(layout, child_env, seconds):
    proc = _spawn(_HOLD_GUARD, child_env, layout.wake_lock, seconds)
    assert proc.stdout.readline().strip() == "locked", proc.stderr.read()
    return proc


def _reap(proc):
    stdout, stderr = proc.communicate(timeout=30)
    assert proc.returncode == 0, stderr
    return stdout


def test_a_guard_held_by_another_process_makes_a_launcher_give_up(layout, child_env):
    holder = _hold_guard(layout, child_env, 1.0)
    try:
        spawned = []
        outcome = try_launch(layout, replace(WakeSettings(), guard_wait_ms=50), spawned.append, clock=SYSTEM_CLOCK)
    finally:
        _reap(holder)
    assert outcome == "guard_busy"
    assert spawned == [] and not layout.wake_token.exists()


def test_a_worker_cleaning_up_waits_out_a_guard_held_by_another_process(layout, child_env):
    token_ids = []
    assert try_launch(layout, WakeSettings(), token_ids.append, clock=SYSTEM_CLOCK) == "spawned"
    holder = _hold_guard(layout, child_env, 0.6)
    try:
        started = time.monotonic()
        release_own_token(layout, token_ids[0])
        waited = time.monotonic() - started
    finally:
        _reap(holder)
    assert waited >= 0.3
    assert read_token(layout) is None and not layout.wake_token.exists()


def test_eight_simultaneous_launchers_start_exactly_one_worker(layout, tmp_path, child_env):
    counter = tmp_path / "spawns.txt"
    start_at = time.time() + 1.5
    procs = [_spawn(_LAUNCH, child_env, layout.root, counter, start_at) for _ in range(8)]
    outcomes = sorted(_reap(proc).strip() for proc in procs)
    assert outcomes == ["already_pending"] * 7 + ["spawned"]
    assert counter.read_text().split() == [read_token(layout).token_id]
