"""In-process deadline for the UserPromptSubmit hook (Plan 4 D7, D21).

Stdlib plus the Claim type only: it is on the hook path. The gate's lock guards memory (the
state and the claim list) and nothing else; every file, stdout and log operation happens
outside it. Best effort, measured against WATCHDOG_TOLERANCE_MS, not a real-time guarantee.
"""
from __future__ import annotations

import errno
import os
import select
import threading
import time
from collections.abc import Callable
from typing import Literal, NoReturn

from agent_context.hooks.payload import HookPayloadError
from agent_context.hooks.sessions import Claim

NON_PROMPT_STDIN_MS = 1000
WATCHDOG_TOLERANCE_MS = 50  # uncalibrated (D7 (c))
_READ_CHUNK = 65536

GateState = Literal["open", "committing", "done", "abandoned"]


class Budget:
    def __init__(self, deadline_ms: int, *, start: float, now: Callable[[], float] = time.monotonic) -> None:
        self._deadline_ms = deadline_ms
        self._start = start
        self._now = now

    def remaining_ms(self) -> float:
        return self._deadline_ms - self.elapsed_ms()

    def elapsed_ms(self) -> float:
        return (self._now() - self._start) * 1000

    def expired(self) -> bool:
        return self.remaining_ms() <= 0

    def deadline_at(self, *, reserve_ms: float = 0) -> float:
        """The deadline on the `now` clock, `reserve_ms` earlier."""
        return self._start + (self._deadline_ms - reserve_ms) / 1000

    def checkpoint(self, stage: str, need_ms: float) -> str | None:
        return f"deadline:{stage}" if self.remaining_ms() < need_ms else None


def _before_write() -> None:
    """Test seam, a no-op in production: runs after the gate became `committing` and before the
    first byte is written, so a test can inject a pause exactly there (D7 (b))."""


class StdinTimeout(Exception):
    """The budget ran out before stdin reached EOF."""


def read_bounded(fd: int, *, max_bytes: int, budget: Budget) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        remaining = budget.remaining_ms()
        if remaining <= 0:
            raise StdinTimeout("stdin did not reach EOF in time")
        ready, _, _ = select.select([fd], [], [], remaining / 1000)
        if not ready:
            continue  # the loop re-checks the remaining time
        chunk = os.read(fd, _READ_CHUNK)
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > max_bytes:
            raise HookPayloadError("stdin exceeds the size limit")
        chunks.append(chunk)


class DeadlineAbandoned(Exception):
    """Reserved for callers that prefer an exception to the boolean results of the gate."""


class OutputGate:
    """The only way a hook writes stdout. open -> committing -> done, or open -> abandoned.
    Claims adopted while open belong to the gate; whoever swaps the list out (commit, abort or
    the watchdog) is its only owner and keeps or releases every claim outside the lock."""

    def __init__(
        self, budget: Budget, stdout_fd: int, *, log: Callable[[str], None],
        exit: Callable[[int], NoReturn] = os._exit,
    ) -> None:
        self._budget = budget
        self._stdout_fd = stdout_fd
        self._log = log
        self._exit = exit
        self._lock = threading.Lock()
        self._state: GateState = "open"
        self._claims: list[Claim] = []
        self._left_open = threading.Event()
        self._watchdog: threading.Thread | None = None

    @property
    def state(self) -> GateState:
        return self._state

    def arm(self) -> None:
        self._watchdog = threading.Thread(target=self._watch, name="hook-deadline-watchdog", daemon=True)
        self._watchdog.start()

    def finish(self) -> None:
        """Call before the main thread returns: the watchdog may be mid-way through its release,
        log and exit(0), and an interpreter that shuts down under it can abort (non-zero exit).
        The watchdog always ends once the gate left `open`, so this returns promptly unless the
        watchdog's release I/O hangs; the wait is then left to the host timeout (D7 (d))."""
        if self._watchdog is not None and self._watchdog is not threading.current_thread():
            self._watchdog.join()

    def adopt(self, claim: Claim) -> bool:
        with self._lock:
            if self._state != "open":
                return False
            self._claims.append(claim)
            return True

    def commit(self, text: str) -> bool:
        if text == "":
            raise ValueError("an empty output must go through abort()")
        data = text.encode("utf-8")  # before the lock: an encode error must leave the gate open
        late = False
        with self._lock:
            if self._state != "open":
                return False
            if self._budget.expired():
                self._state, late = "abandoned", True
            else:
                self._state = "committing"
            claims, self._claims = self._claims, []
        self._left_open.set()
        if late:
            self._release_all(claims)
            self._log("deadline: commit refused after the deadline")
            return False

        written = 0
        try:
            _before_write()
            lateness_ms = -self._budget.remaining_ms()
            while written < len(data):
                count = os.write(self._stdout_fd, data[written:])
                if count <= 0:
                    raise OSError(errno.EIO, "write made no progress")
                written += count
        except BaseException as exc:
            with self._lock:
                self._state = "done"
            self._release_all(claims)
            if not isinstance(exc, OSError):
                raise
            self._log(f"stdout_write_failed written={written}/{len(data)} error={exc!r}")
            return False
        with self._lock:
            self._state = "done"
        for claim in claims:
            try:
                claim.keep()
            except Exception as exc:
                self._log(f"keeping marker {claim.name} failed: {exc!r}")
        self._log(f"commit_start_lateness_ms={lateness_ms:.1f}")
        return True

    def abort(self, reason: str) -> None:
        with self._lock:
            if self._state != "open":
                return
            self._state = "abandoned"
            claims, self._claims = self._claims, []
        self._left_open.set()
        self._release_all(claims)
        self._log(f"abort: {reason}")

    def _release_all(self, claims: list[Claim]) -> None:
        for claim in claims:
            try:
                claim.release()
            except Exception as exc:
                self._log(f"releasing marker {claim.name} failed: {exc!r}")

    def _watch(self) -> None:
        while not self._left_open.is_set():
            remaining = self._budget.remaining_ms()
            if remaining <= 0:
                break
            self._left_open.wait(remaining / 1000)
        else:
            return
        with self._lock:
            if self._state != "open":
                return  # committing, done or abandoned: never end the process from here
            self._state = "abandoned"
            claims, self._claims = self._claims, []
        self._left_open.set()
        self._release_all(claims)
        self._log(f"deadline: watchdog exit elapsed_ms={self._budget.elapsed_ms():.1f}")
        self._exit(0)
