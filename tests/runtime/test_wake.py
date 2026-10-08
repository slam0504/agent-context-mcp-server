import errno
import fcntl
import os
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from agent_context.config.models import WakeSettings
from agent_context.runtime.pending import new_marker, write_marker
from agent_context.runtime.statefiles import atomic_write_json, format_utc
from agent_context.runtime.wake import read_token, release_own_token, try_launch

WAKE = WakeSettings()
STALE = timedelta(seconds=WAKE.stale_seconds)


class RecordingSpawner:
    def __init__(self, *, fail=False, before=None):
        self.calls: list[str] = []
        self._fail = fail
        self._before = before

    def __call__(self, token_id):
        self.calls.append(token_id)
        if self._before is not None:
            self._before()
        if self._fail:
            raise OSError("cannot spawn")


def _write_token(layout, token_id, created_at, *, owner_pid=4242):
    atomic_write_json(layout.wake_token, {"token_id": token_id, "owner_pid": owner_pid, "created_at": format_utc(created_at)})


def test_without_a_token_a_launcher_writes_one_and_spawns_a_worker(layout, clock):
    spawner = RecordingSpawner()
    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawned"
    token = read_token(layout)
    assert spawner.calls == [token.token_id]
    assert (token.owner_pid, token.created_at) == (os.getpid(), clock.now())
    assert sorted(p.name for p in layout.root.iterdir() if p.is_file()) == ["wake.lock", "wake.token"]


def test_a_live_token_means_a_worker_is_already_responsible(layout, clock):
    _write_token(layout, "A", clock.now() - timedelta(seconds=10))
    before = layout.wake_token.read_bytes()
    spawner = RecordingSpawner()
    assert try_launch(layout, WAKE, spawner, clock=clock) == "already_pending"
    assert spawner.calls == [] and layout.wake_token.read_bytes() == before


def test_an_expired_token_is_replaced_by_a_new_one(layout, clock):
    _write_token(layout, "A", clock.now() - STALE - timedelta(seconds=1))
    spawner = RecordingSpawner()
    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawned"
    assert read_token(layout).token_id == spawner.calls[0] != "A"


@pytest.mark.parametrize(
    ("created_offset", "expected"),
    [
        (-STALE, "already_pending"),
        (-STALE - timedelta(microseconds=1), "spawned"),
        (STALE, "already_pending"),
        (STALE + timedelta(microseconds=1), "spawned"),
    ],
)
def test_expiry_boundaries_are_inclusive_in_the_past_and_in_the_future(layout, clock, created_offset, expected):
    _write_token(layout, "A", clock.now() + created_offset)
    assert try_launch(layout, WAKE, RecordingSpawner(), clock=clock) == expected


def test_the_stale_threshold_comes_from_the_wake_settings(layout, clock):
    _write_token(layout, "A", clock.now() - timedelta(seconds=11))
    assert try_launch(layout, replace(WAKE, stale_seconds=10), RecordingSpawner(), clock=clock) == "spawned"


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"{truncated",
        b"[]",
        b"{}",
        b'{"token_id": "A", "owner_pid": 1}',
        b'{"token_id": "A", "created_at": "2026-10-08T00:00:00+00:00"}',
        b'{"token_id": "", "owner_pid": 1, "created_at": "2026-10-08T00:00:00+00:00"}',
        b'{"token_id": "A", "owner_pid": "1", "created_at": "2026-10-08T00:00:00+00:00"}',
        b'{"token_id": "A", "owner_pid": 1, "created_at": "2026-10-08T00:00:00"}',
    ],
)
def test_an_incomplete_unparseable_or_naive_token_is_replaced(layout, clock, content):
    layout.wake_token.write_bytes(content)
    assert read_token(layout) is None
    spawner = RecordingSpawner()
    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawned"
    assert read_token(layout).token_id == spawner.calls[0]


def test_a_failed_spawn_removes_the_launchers_own_token(layout, clock):
    spawner = RecordingSpawner(fail=True)
    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawn_failed"
    assert len(spawner.calls) == 1
    assert not layout.wake_token.exists()


def test_a_failed_spawn_never_removes_a_token_that_replaced_its_own(layout, clock):
    spawner = RecordingSpawner(fail=True, before=lambda: _write_token(layout, "B", clock.now()))
    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawn_failed"
    assert read_token(layout).token_id == "B"


def test_release_deletes_only_the_token_it_owns(layout, clock):
    first = RecordingSpawner()
    assert try_launch(layout, WAKE, first, clock=clock) == "spawned"
    clock.advance(WAKE.stale_seconds + 1)
    second = RecordingSpawner()
    assert try_launch(layout, WAKE, second, clock=clock) == "spawned"
    release_own_token(layout, first.calls[0])
    assert read_token(layout).token_id == second.calls[0]
    release_own_token(layout, second.calls[0])
    assert not layout.wake_token.exists()


def test_release_syncs_the_state_dir_once_after_deleting_its_own_token(layout, clock, fsync_log):
    _write_token(layout, "A", clock.now())
    fsync_log.clear()
    release_own_token(layout, "A")
    assert not layout.wake_token.exists()
    assert fsync_log == [layout.root]


def test_release_syncs_the_state_dir_when_the_delete_fails_and_the_delete_error_wins(layout, clock, fsync_log, monkeypatch):
    _write_token(layout, "A", clock.now())
    fsync_log.clear()

    def refuse(self, missing_ok=False):
        raise PermissionError(errno.EACCES, "denied")

    monkeypatch.setattr(type(layout.wake_token), "unlink", refuse)
    with pytest.raises(PermissionError):
        release_own_token(layout, "A")
    assert fsync_log == [layout.root]


def test_a_failing_cleanup_never_replaces_the_spawn_failed_outcome(layout, clock, monkeypatch):
    real = os.fsync
    armed = []

    def failing_fsync(fd):
        if armed:
            raise OSError(errno.EIO, "disk gone")
        real(fd)

    monkeypatch.setattr(os, "fsync", failing_fsync)
    spawner = RecordingSpawner(fail=True, before=lambda: armed.append(True))
    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawn_failed"
    assert len(spawner.calls) == 1
    assert not layout.wake_token.exists()


def test_a_failed_spawn_gives_up_on_a_busy_guard_within_guard_wait_and_leaves_the_token(layout, clock):
    timers = []
    spawner = RecordingSpawner(fail=True, before=lambda: timers.append(_hold_guard_for(layout, 1.0)))
    started = time.monotonic()
    outcome = try_launch(layout, WakeSettings(guard_wait_ms=50), spawner, clock=clock)
    waited = time.monotonic() - started
    token = read_token(layout)
    timers[0].join()
    assert outcome == "spawn_failed"
    assert waited < 0.5
    assert token is not None and token.token_id == spawner.calls[0]


def test_a_failed_spawn_deletes_its_token_and_syncs_the_state_dir_when_the_guard_is_free(layout, clock, fsync_log):
    spawner = RecordingSpawner(fail=True, before=fsync_log.clear)
    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawn_failed"
    assert not layout.wake_token.exists()
    assert fsync_log == [layout.root]


def test_release_with_no_token_is_a_no_op(layout):
    release_own_token(layout, "A")
    assert not layout.wake_token.exists()


def test_read_token_reports_what_was_written_and_needs_no_lock(layout, clock):
    _write_token(layout, "A", clock.now(), owner_pid=77)
    with open(layout.wake_lock, "a+") as guard:
        fcntl.flock(guard.fileno(), fcntl.LOCK_EX)
        token = read_token(layout)
    assert (token.token_id, token.owner_pid, token.created_at) == ("A", 77, clock.now())


def test_a_launcher_gives_up_when_the_guard_stays_busy_and_leaves_pending_work_alone(layout, clock):
    write_marker(layout, new_marker(Path("/work/a.md"), reason="post_tool_use", tool=None, clock=clock))
    pending_before = sorted(p.name for p in layout.dirty_dir.iterdir())
    spawner = RecordingSpawner()
    with open(layout.wake_lock, "a+") as guard:
        fcntl.flock(guard.fileno(), fcntl.LOCK_EX)
        started = time.monotonic()
        outcome = try_launch(layout, WAKE, spawner, clock=clock)
        waited = time.monotonic() - started
    assert outcome == "guard_busy"
    assert waited >= WAKE.guard_wait_ms / 1000 * 0.8
    assert spawner.calls == [] and not layout.wake_token.exists()
    assert sorted(p.name for p in layout.dirty_dir.iterdir()) == pending_before


def _hold_guard_for(layout, seconds, *, then=None):
    handle = open(layout.wake_lock, "a+")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)

    def release():
        if then is not None:
            then()
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()

    timer = threading.Timer(seconds, release)
    timer.start()
    return timer


def test_release_keeps_retrying_through_guard_contention_until_the_token_is_gone(layout, clock):
    _write_token(layout, "A", clock.now())
    timer = _hold_guard_for(layout, 0.3)
    started = time.monotonic()
    release_own_token(layout, "A", retry_interval_seconds=0.005)
    waited = time.monotonic() - started
    timer.join()
    assert waited >= 0.25
    assert not layout.wake_token.exists()


def test_release_stops_once_the_token_turns_out_to_belong_to_someone_else(layout, clock):
    _write_token(layout, "A", clock.now())
    timer = _hold_guard_for(layout, 0.2, then=lambda: _write_token(layout, "B", clock.now()))
    release_own_token(layout, "A", retry_interval_seconds=0.005)
    timer.join()
    assert read_token(layout).token_id == "B"


class _NaiveClock:
    def now(self):
        return datetime(2026, 10, 8)


def test_a_launcher_with_a_naive_clock_writes_no_token_and_spawns_nothing(layout, taipei_tz):
    spawner = RecordingSpawner()
    with pytest.raises(ValueError):
        try_launch(layout, WAKE, spawner, clock=_NaiveClock())
    assert spawner.calls == [] and not layout.wake_token.exists()
    with open(layout.wake_lock, "a+") as guard:
        fcntl.flock(guard.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_a_token_written_under_a_non_utc_local_zone_carries_the_utc_time(layout, clock, taipei_tz):
    assert try_launch(layout, WAKE, RecordingSpawner(), clock=clock) == "spawned"
    assert '"created_at": "2026-10-08T00:00:00+00:00"' in layout.wake_token.read_text(encoding="utf-8")
    assert read_token(layout).created_at == clock.now()
