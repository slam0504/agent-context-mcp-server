"""Writer lock (Part B): a single cooperative lock over
config.local.state_dir/writer.lock, taken via fcntl.flock (spec 6.3's single-writer
discipline). Every `*_locked` core function (Task 7-9) requires the caller to already
hold a WriterLease for this exact path; only the public wrapper acquires the lock
itself, so Plan 2b can wrap marker/request claiming and status updates in the SAME
lease instead of taking the lock twice.
"""
from __future__ import annotations

import errno
import fcntl
import math
import time
from pathlib import Path


class WriterLockBusy(RuntimeError):
    """Raised by WriterLock.__enter__ when the lock could not be acquired within
    wait_seconds. wait_seconds=0.0 (the default) is a single non-blocking attempt --
    callers must never wait unbounded (Global Constraints)."""


class InvalidLease(RuntimeError):
    """Raised by WriterLease.ensure_active() when the lease is not a live, active
    lease for the expected lock path: forged (not built by WriterLock), built for a
    different lock_path, or already released (stale)."""


_LEASE_SENTINEL = object()
"""Module-private: WriterLease.__init__ requires this exact object, so a lease built
by calling WriterLease(...) directly (without going through WriterLock) can never
pass construction. A forged lease that instead bypasses __init__ entirely (e.g.
object.__new__(WriterLease), then setting lock_path/_active by hand) is caught by
_ACTIVE_LEASES below instead -- identity, not field values, is what ensure_active()
ultimately trusts."""

_ACTIVE_LEASES: dict[str, "WriterLease"] = {}
"""lock_path (resolved to a string) -> the single WriterLease object WriterLock
currently considers live for that path. ensure_active() requires `self` to BE that
exact object (identity, not equality) -- a forged lease is a different Python object
even if every field is copied, and a stale lease's entry has already been removed by
WriterLock.__exit__."""


def _registry_key(lock_path: Path) -> str:
    return str(lock_path.resolve())


class WriterLease:
    """Proof of holding config.local.state_dir/writer.lock. Only
    WriterLock.__enter__ constructs a valid one."""

    def __init__(self, lock_path: Path, _sentinel: object) -> None:
        if _sentinel is not _LEASE_SENTINEL:
            raise InvalidLease("WriterLease must be constructed by WriterLock, not directly")
        self.lock_path = lock_path
        self._active = True

    def ensure_active(self, expected_lock_path: Path) -> None:
        if not self._active:
            raise InvalidLease(f"writer lease for {self.lock_path} is no longer active (released)")
        if self.lock_path != expected_lock_path:
            raise InvalidLease(f"writer lease is for {self.lock_path!r}, expected {expected_lock_path!r}")
        if _ACTIVE_LEASES.get(_registry_key(expected_lock_path)) is not self:
            raise InvalidLease(f"writer lease for {self.lock_path} is not the currently held lease (forged or stale)")

    def _deactivate(self) -> None:
        self._active = False


class WriterLock:
    """Context manager: `with WriterLock(lock_path) as lease:` takes an exclusive
    fcntl.flock on lock_path (created if missing) and yields a WriterLease.
    wait_seconds=0.0 is a single non-blocking attempt -> WriterLockBusy immediately
    on contention; wait_seconds>0 polls up to that many seconds before giving up."""

    _POLL_INTERVAL_SECONDS = 0.05

    def __init__(self, lock_path: Path, wait_seconds: float = 0.0) -> None:
        if not math.isfinite(wait_seconds) or wait_seconds < 0:
            raise ValueError(f"wait_seconds must be a finite number >= 0, got {wait_seconds!r}")
        self._lock_path = lock_path
        self._wait_seconds = wait_seconds
        self._fh = None
        self._lease: WriterLease | None = None

    def __enter__(self) -> WriterLease:
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self._lock_path, "a+")
        deadline = time.monotonic() + self._wait_seconds
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN):
                    fh.close()
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    fh.close()
                    raise WriterLockBusy(f"writer lock busy: {self._lock_path}") from exc
                time.sleep(min(self._POLL_INTERVAL_SECONDS, remaining))
        self._fh = fh
        self._lease = WriterLease(self._lock_path, _LEASE_SENTINEL)
        _ACTIVE_LEASES[_registry_key(self._lock_path)] = self._lease
        return self._lease

    def __exit__(self, exc_type, exc, tb) -> None:
        assert self._fh is not None
        assert self._lease is not None
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()
            key = _registry_key(self._lock_path)
            if _ACTIVE_LEASES.get(key) is self._lease:
                del _ACTIVE_LEASES[key]
            self._lease._deactivate()
