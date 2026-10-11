"""Durable state-file primitives shared by the whole runtime package (spec 6.3, 6.7).

Every write goes temp file in the same directory -> fsync -> rename (overwrite) or link
(no overwrite) -> fsync of the directory, so a reader only ever sees a complete file and a
crash leaves at most a `.tmp-*` leftover, which list_entries() never reports.
"""
from __future__ import annotations

import errno
import json
import os
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from agent_context.config.models import AppConfig

TMP_PREFIX = ".tmp-"


class Clock(Protocol):
    def now(self) -> datetime: ...


class _SystemClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)


SYSTEM_CLOCK: Clock = _SystemClock()


def require_utc(value: datetime) -> datetime:
    """Normalize an aware datetime to UTC. A naive one is refused: astimezone() would read it
    as machine-local time and silently shift every timestamp we persist."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"naive datetime {value!r} cannot be written to a state file")
    return value.astimezone(timezone.utc)


def format_utc(value: datetime) -> str:
    return require_utc(value).isoformat()


def parse_utc(value: object) -> datetime:
    """Strict reader for every timestamp in a state file (C17): a string that carries a UTC
    offset. A naive value is rejected rather than guessed at, because the writer always
    emits an aware one, so a naive value means the file is damaged or foreign."""
    if not isinstance(value, str):
        raise ValueError(f"timestamp must be a string, got {type(value).__name__}")
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError(f"timestamp {value!r} has no UTC offset")
        return parsed.astimezone(timezone.utc)
    except OverflowError as exc:
        raise ValueError(f"timestamp {value!r} is out of range") from exc


@dataclass(frozen=True)
class StateLayout:
    root: Path

    @classmethod
    def for_config(cls, config: AppConfig) -> StateLayout:
        return cls(config.local.state_dir)

    @property
    def writer_lock(self) -> Path:
        return self.root / "writer.lock"

    @property
    def wake_lock(self) -> Path:
        return self.root / "wake.lock"

    @property
    def wake_token(self) -> Path:
        return self.root / "wake.token"

    @property
    def status(self) -> Path:
        return self.root / "status.json"

    @property
    def dirty_dir(self) -> Path:
        return self.root / "dirty"

    @property
    def requests_pending_dir(self) -> Path:
        return self.root / "requests" / "pending"

    @property
    def processing_dir(self) -> Path:
        return self.root / "processing"

    @property
    def logs_dir(self) -> Path:
        return self.root / "logs"

    def ensure_dirs(self) -> None:
        for directory in (self.dirty_dir, self.requests_pending_dir, self.processing_dir, self.logs_dir):
            directory.mkdir(parents=True, exist_ok=True)


def read_regular_file(path: Path) -> bytes:
    """Read a state file without ever blocking on a special file. Opening a FIFO for reading
    waits for a writer, so the file is opened non-blocking, the SAME descriptor is checked to be
    a regular file (a symlink to a FIFO or a device is judged by what it points to), and only
    then read. A file that is not regular is an OSError, exactly like one that cannot be read."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, "rb") as handle:
        return handle.read()


def fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def synced_dirs() -> Iterator[set[Path]]:
    """Batch of directory mutations: callers add every directory BEFORE touching it, and all
    of them are fsynced on exit, failure included, so entries already created, renamed or
    removed before a mid-batch error are durable. The original error always wins over an
    fsync error raised while unwinding."""
    touched: set[Path] = set()
    try:
        yield touched
    except BaseException:
        for directory in sorted(touched):
            try:
                fsync_dir(directory)
            except OSError:
                pass
        raise
    first_error: OSError | None = None
    for directory in sorted(touched):
        try:
            fsync_dir(directory)
        except OSError as exc:
            first_error = first_error or exc
    if first_error is not None:
        raise first_error


def _write_temp(path: Path, data: bytes) -> Path:
    temp = path.with_name(f"{TMP_PREFIX}{path.name}-{secrets.token_hex(8)}")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return temp


def atomic_write_bytes(path: Path, data: bytes) -> None:
    with synced_dirs() as touched:
        touched.add(path.parent)
        temp = _write_temp(path, data)
        try:
            os.replace(temp, path)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise


def atomic_write_json(path: Path, obj: object) -> None:
    atomic_write_bytes(path, json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8"))


def link_new(path: Path, data: bytes) -> bool:
    """Publish `data` at `path` only if nothing is there yet. Returns False, leaving the
    existing file untouched, when `path` already exists. The directory is synced either way:
    the temporary entry was created and removed in it."""
    with synced_dirs() as touched:
        touched.add(path.parent)
        temp = _write_temp(path, data)
        try:
            os.link(temp, path)
        except FileExistsError:
            return False
        finally:
            temp.unlink(missing_ok=True)
    return True


def list_entries(directory: Path) -> list[Path]:
    try:
        entries = [entry for entry in directory.iterdir() if not entry.name.startswith(TMP_PREFIX)]
    except FileNotFoundError:
        return []
    return sorted(entries)
