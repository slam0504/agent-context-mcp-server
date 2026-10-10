"""The one capped log shared by the launcher, the coordinator and the detached worker
(spec 6.9). Writing a log line must never be the reason a hook or a worker fails, so
log_event swallows every error."""
from __future__ import annotations

import os

from agent_context.runtime.statefiles import Clock, StateLayout, format_utc

LOG_NAME = "worker.log"
LOG_BACKUP_NAME = "worker.log.1"
LOG_MAX_BYTES = 1_048_576


def _rotate_if_needed(layout: StateLayout) -> None:
    current = layout.logs_dir / LOG_NAME
    try:
        if current.stat().st_size > LOG_MAX_BYTES:
            os.replace(current, layout.logs_dir / LOG_BACKUP_NAME)
    except FileNotFoundError:
        pass


def open_capped_log(layout: StateLayout) -> int:
    """A descriptor for appending to worker.log. A log above the cap is first moved to
    worker.log.1 (replacing the previous backup), so at most two files of about the cap exist."""
    layout.logs_dir.mkdir(parents=True, exist_ok=True)
    _rotate_if_needed(layout)
    return os.open(layout.logs_dir / LOG_NAME, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)


def log_event(layout: StateLayout, clock: Clock, message: str) -> None:
    try:
        line = f"{format_utc(clock.now())} pid={os.getpid()} {message.replace(chr(10), ' ')}\n"
        fd = open_capped_log(layout)
        try:
            os.write(fd, line.encode("utf-8", errors="backslashreplace"))
        finally:
            os.close(fd)
    except Exception:
        pass
