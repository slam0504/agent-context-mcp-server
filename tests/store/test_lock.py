import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agent_context.store.lock import InvalidLease, WriterLease, WriterLock, WriterLockBusy

_HOLD_LOCK_SCRIPT = """
import sys, time
from pathlib import Path
from agent_context.store.lock import WriterLock

lock_path = Path(sys.argv[1])
hold_seconds = float(sys.argv[2])
with WriterLock(lock_path):
    print("locked", flush=True)
    time.sleep(hold_seconds)
"""


def _spawn_lock_holder(repo_src: Path, lock_path: Path, hold_seconds: float) -> subprocess.Popen:
    script_path = lock_path.parent / "_hold_lock.py"
    script_path.write_text(_HOLD_LOCK_SCRIPT, encoding="utf-8")
    full_env = os.environ.copy()
    full_env["PYTHONPATH"] = str(repo_src)
    proc = subprocess.Popen(
        [sys.executable, str(script_path), str(lock_path), str(hold_seconds)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=full_env,
    )
    line = proc.stdout.readline()
    assert line.strip() == "locked", f"lock holder did not report ready: stdout={line!r} stderr={proc.stderr.read()!r}"
    return proc


def _reap(holder: subprocess.Popen) -> None:
    holder.wait(timeout=5)
    holder.stdout.close()
    holder.stderr.close()
    assert holder.returncode == 0


def _repo_src() -> Path:
    # tests/store/test_lock.py -> tests/store -> tests -> repo root -> src
    return Path(__file__).resolve().parent.parent.parent / "src"


def test_subprocess_holds_lock_then_parent_gets_lockbusy_then_succeeds_after_release(tmp_path):
    lock_path = tmp_path / "writer.lock"
    holder = _spawn_lock_holder(_repo_src(), lock_path, hold_seconds=1.5)
    try:
        with pytest.raises(WriterLockBusy):
            with WriterLock(lock_path, wait_seconds=0.0):
                pass
    finally:
        _reap(holder)

    # Subprocess has released the lock: a fresh non-blocking acquisition now succeeds.
    with WriterLock(lock_path, wait_seconds=0.0) as lease:
        assert lease.lock_path == lock_path


def test_wait_seconds_polls_until_subprocess_releases(tmp_path):
    lock_path = tmp_path / "writer.lock"
    holder = _spawn_lock_holder(_repo_src(), lock_path, hold_seconds=1.0)
    try:
        started = time.monotonic()
        with WriterLock(lock_path, wait_seconds=5.0) as lease:
            elapsed = time.monotonic() - started
            assert elapsed >= 0.9, "wrapper returned before the subprocess actually released the lock"
            assert lease.lock_path == lock_path
    finally:
        _reap(holder)


def test_ensure_active_rejects_forged_lease(tmp_path):
    lock_path = tmp_path / "writer.lock"
    forged = object.__new__(WriterLease)
    forged.lock_path = lock_path
    forged._active = True

    with pytest.raises(InvalidLease):
        forged.ensure_active(lock_path)


def test_writer_lease_constructor_rejects_a_hand_built_sentinel(tmp_path):
    lock_path = tmp_path / "writer.lock"
    with pytest.raises(InvalidLease):
        WriterLease(lock_path, object())


def test_ensure_active_rejects_mismatched_lock_path(tmp_path):
    with WriterLock(tmp_path / "writer.lock") as lease:
        with pytest.raises(InvalidLease):
            lease.ensure_active(tmp_path / "other.lock")


def test_ensure_active_rejects_stale_lease_after_context_exit(tmp_path):
    lock_path = tmp_path / "writer.lock"
    with WriterLock(lock_path) as lease:
        pass

    with pytest.raises(InvalidLease):
        lease.ensure_active(lock_path)


def test_lock_file_created_under_parent_directory_that_does_not_yet_exist(tmp_path):
    lock_path = tmp_path / "nested" / "state" / "writer.lock"
    with WriterLock(lock_path) as lease:
        assert lock_path.exists()
        assert lease.lock_path == lock_path


def test_second_acquisition_in_same_process_after_release_succeeds(tmp_path):
    lock_path = tmp_path / "writer.lock"
    with WriterLock(lock_path) as lease1:
        assert lease1.lock_path == lock_path
    with WriterLock(lock_path) as lease2:
        assert lease2.lock_path == lock_path


@pytest.mark.parametrize("wait_seconds", [-1.0, float("nan"), float("inf")])
def test_wait_seconds_must_be_a_finite_non_negative_number(tmp_path, wait_seconds):
    # nan and inf would make the contention loop poll forever (its deadline never passes).
    lock_path = tmp_path / "writer.lock"

    with pytest.raises(ValueError, match="wait_seconds"):
        WriterLock(lock_path, wait_seconds=wait_seconds)

    assert not lock_path.exists()
