"""Wake token and guard lock (spec 6.4, C12, C17): at most one detached worker is started
per burst of pending work, and a worker only ever removes its own token.

Every create / replace / delete of wake.token happens inside the guard lock (wake.lock),
which is held for microseconds. A token may also be a cooldown (spec 6.4): written by a worker
that could not record its outcome durably, it keeps launchers from spawning another worker
until it ages out like any token, and nobody owns it, so no worker ever deletes it.
A launcher gives up after guard_wait_ms and leaves the work pending, and its spawn-failure
cleanup is bounded the same way; a worker cleaning up its own token must not give up
(release_own_token).
"""
from __future__ import annotations

import errno
import fcntl
import json
import os
import secrets
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal, Protocol

from agent_context.runtime.statefiles import (
    Clock,
    StateLayout,
    atomic_write_json,
    format_utc,
    parse_utc,
    read_regular_file,
    synced_dirs,
)

if TYPE_CHECKING:
    from agent_context.config.models import WakeSettings

LaunchOutcome = Literal["spawned", "already_pending", "cooldown", "guard_busy", "spawn_failed"]

_GUARD_POLL_SECONDS = 0.002


@dataclass(frozen=True)
class WakeToken:
    token_id: str
    owner_pid: int
    created_at: datetime
    cooldown: bool = False


class Spawner(Protocol):
    def __call__(self, token_id: str) -> None: ...


class _GuardBusy(Exception):
    pass


@contextmanager
def _guard(layout: StateLayout, *, wait_seconds: float, poll_seconds: float = _GUARD_POLL_SECONDS) -> Iterator[None]:
    handle = open(layout.wake_lock, "a+")
    try:
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                if time.monotonic() >= deadline:
                    raise _GuardBusy from exc
                time.sleep(poll_seconds)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def read_token(layout: StateLayout) -> WakeToken | None:
    """Unlocked read. A token that is missing, unparseable, incomplete or carries a naive
    timestamp is None: all of them mean "no worker is responsible". `cooldown` is optional:
    absent or false is an ordinary worker token, and anything but a boolean is damage."""
    try:
        data = json.loads(read_regular_file(layout.wake_token))
        token_id, owner_pid = data["token_id"], data["owner_pid"]
        if not isinstance(token_id, str) or not token_id or isinstance(owner_pid, bool) or not isinstance(owner_pid, int):
            return None
        cooldown = data.get("cooldown", False)
        if not isinstance(cooldown, bool):
            return None
        return WakeToken(token_id, owner_pid, parse_utc(data["created_at"]), cooldown)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


def _is_live(token: WakeToken, now: datetime, stale_seconds: int) -> bool:
    # A creation time more than stale_seconds in the future (clock moved back) is as
    # untrustworthy as one that old, so the distance is measured in both directions.
    return abs(now - token.created_at) <= timedelta(seconds=stale_seconds)


def try_launch(
    layout: StateLayout, wake: WakeSettings, spawner: Spawner, *, clock: Clock, log: Callable[[str], None] | None = None,
) -> LaunchOutcome:
    """`log`, when given, receives one line for a failed spawn and one for a failed token
    cleanup; neither changes the returned outcome. A live cooldown token is reported as
    "cooldown", not "already_pending": no worker is on its way, the state directory is
    known to be failing."""
    now = clock.now()
    try:
        with _guard(layout, wait_seconds=wake.guard_wait_ms / 1000):
            existing = read_token(layout)
            if existing is not None and _is_live(existing, now, wake.stale_seconds):
                return "cooldown" if existing.cooldown else "already_pending"
            token = WakeToken(secrets.token_hex(16), os.getpid(), now)
            atomic_write_json(
                layout.wake_token,
                {"token_id": token.token_id, "owner_pid": token.owner_pid, "created_at": format_utc(token.created_at)},
            )
    except _GuardBusy:
        return "guard_busy"
    # Outside the guard on purpose: starting a process must never hold up other launchers.
    try:
        spawner(token.token_id)
    except Exception as exc:
        if log is not None:
            log(f"spawning the worker for token {token.token_id} failed: {exc!r}")
        # A failing cleanup must not replace the outcome: the spawner failed, and the
        # leftover token (if any) expires on its own after stale_seconds.
        try:
            _release_launcher_token(layout, token.token_id, wait_seconds=wake.guard_wait_ms / 1000)
        except OSError as cleanup_exc:
            if log is not None:
                log(f"removing token {token.token_id} after the failed spawn failed: {cleanup_exc!r}")
        return "spawn_failed"
    return "spawned"


def install_cooldown(
    layout: StateLayout, wake: WakeSettings, *, clock: Clock, own_token_id: str | None = None,
    log: Callable[[str], None] | None = None,
) -> bool:
    """A worker whose outcome could not be recorded durably (spec 6.4) leaves a cooldown token:
    a new token_id, so the cleanup of the worker's own token can never delete it, aging out
    after stale_seconds exactly like a worker token. Everything happens inside the guard lock.
    A live token that is not the caller's own is left alone (that worker or cooldown already
    holds the line); the caller's own token, which a run that failed before reaching the writer
    lease has not released yet, is replaced. Returns whether a cooldown was installed. It never
    raises: a guard or write failure is logged and means no cooldown, and there is no fallback."""
    now = clock.now()
    try:
        with _guard(layout, wait_seconds=wake.guard_wait_ms / 1000):
            existing = read_token(layout)
            if existing is not None and existing.token_id != own_token_id and _is_live(existing, now, wake.stale_seconds):
                if log is not None:
                    log(f"not installing a cooldown: token {existing.token_id} is still live")
                return False
            atomic_write_json(
                layout.wake_token,
                {
                    "token_id": secrets.token_hex(16), "owner_pid": os.getpid(), "created_at": format_utc(now),
                    "cooldown": True,
                },
            )
    except _GuardBusy:
        if log is not None:
            log("cannot install a cooldown: the wake guard stayed busy")
        return False
    except Exception as exc:
        if log is not None:
            log(f"cannot install a cooldown: {exc!r}")
        return False
    return True


def _delete_token_if_owned(layout: StateLayout, token_id: str) -> None:
    """Caller holds the guard lock."""
    current = read_token(layout)
    if current is not None and current.token_id == token_id:
        with synced_dirs() as touched:
            touched.add(layout.root)
            layout.wake_token.unlink(missing_ok=True)


def _release_launcher_token(layout: StateLayout, token_id: str, *, wait_seconds: float) -> None:
    """A launcher's cleanup after a failed spawn: bounded by the same guard_wait_ms as every
    other launcher step. If the guard stays busy the token is left behind and the stale rule
    replaces it later; a launcher must never hang on a guard it cannot get."""
    try:
        with _guard(layout, wait_seconds=wait_seconds):
            _delete_token_if_owned(layout, token_id)
    except _GuardBusy:
        pass


def release_own_token(layout: StateLayout, token_id: str, *, retry_interval_seconds: float = 0.01) -> None:
    """Delete wake.token only if it still carries `token_id`. Unlike a launcher this never
    gives up on a busy guard lock: leaving a live token behind would make later launchers
    believe a worker is on its way (spec 6.4)."""
    while True:
        try:
            with _guard(layout, wait_seconds=0, poll_seconds=retry_interval_seconds):
                _delete_token_if_owned(layout, token_id)
                return
        except _GuardBusy:
            time.sleep(retry_interval_seconds)
