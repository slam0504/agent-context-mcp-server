"""Best-effort shadow log for the UserPromptSubmit hook (Plan 4 D14).

One append-only file per UTC day, `state/shadow/shadow-YYYYMMDD.jsonl`. Nothing ever renames or
overwrites a file and there is no lock, so a writer that still holds yesterday's descriptor
still lands in a file that stays visible. Loss is detectable, not excluded: an `.overflow`
marker (daily cap reached), corrupt lines (a write cut short and interleaved) and begin
records without a decision.

Hook path: stdlib plus the light runtime modules; it must never import the coordinator.
"""
from __future__ import annotations

import errno
import json
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from agent_context.runtime.statefiles import SYSTEM_CLOCK, Clock, StateLayout
from agent_context.runtime.worklog import log_event

SHADOW_RECORD_MAX_BYTES = 4096
SHADOW_DAILY_CAP_BYTES = 5 * 1024 * 1024
SHADOW_RETENTION_DAYS = 14

_NAME = re.compile(r"shadow-(\d{8})\.(jsonl|overflow)")


def shadow_dir(layout: StateLayout) -> Path:
    return layout.root / "shadow"


def shadow_log_path(layout: StateLayout, day: date) -> Path:
    return shadow_dir(layout) / f"shadow-{day:%Y%m%d}.jsonl"


def _overflow_path(layout: StateLayout, day: date) -> Path:
    return shadow_dir(layout) / f"shadow-{day:%Y%m%d}.overflow"


def _open_append(path: Path) -> int:
    """Like worklog.open_capped_log's open (non-blocking, then a regular-file check on the same
    descriptor so a FIFO cannot block the hook) but without its worker.log name and rotation."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
    except BaseException:
        os.close(fd)
        raise
    return fd


def _encode(record: Mapping[str, Any]) -> bytes:
    text = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    return b"\n" + text.encode("utf-8", errors="backslashreplace") + b"\n"


def _fit(record: Mapping[str, Any]) -> bytes | None:
    data = _encode(record)
    if len(data) <= SHADOW_RECORD_MAX_BYTES:
        return data
    shrunk = dict(record)
    shrunk["truncated"] = True
    candidates = shrunk.get("candidates")
    if isinstance(candidates, list):
        candidates = list(candidates)
        while candidates:
            candidates.pop()
            shrunk["candidates"] = candidates
            data = _encode(shrunk)
            if len(data) <= SHADOW_RECORD_MAX_BYTES:
                return data
    shrunk.pop("prompt_text", None)
    data = _encode(shrunk)
    return data if len(data) <= SHADOW_RECORD_MAX_BYTES else None


def append_shadow_record(
    layout: StateLayout, record: Mapping[str, Any], *, day: date, clock: Clock = SYSTEM_CLOCK,
) -> None:
    """Never raises: every failure is a log_event line and the record is dropped."""
    try:
        data = _fit(record)
        if data is None:
            log_event(layout, clock, "shadow log: record exceeds the size limit even when shrunk, dropped")
            return
        shadow_dir(layout).mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = _open_append(shadow_log_path(layout, day))
        try:
            if os.fstat(fd).st_size >= SHADOW_DAILY_CAP_BYTES:
                os.close(_open_append(_overflow_path(layout, day)))
                return
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                view = view[written:]
        finally:
            os.close(fd)
    except Exception as exc:
        log_event(layout, clock, f"shadow log: append failed: {exc!r}")


@dataclass(frozen=True)
class ShadowReadResult:
    records: tuple[dict[str, Any], ...]
    corrupt_lines: int
    unmatched_begins: int
    overflowed: bool


def read_shadow_records(path: Path) -> ShadowReadResult:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raw = b""
    records: list[dict[str, Any]] = []
    corrupt = 0
    for line in raw.decode("utf-8", errors="replace").split("\n"):
        if not line.strip():
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            corrupt += 1
            continue
        if isinstance(parsed, dict):
            records.append(parsed)
        else:
            corrupt += 1
    decided = {r.get("invocation_id") for r in records if r.get("record_type") == "decision"}
    unmatched = sum(
        1 for r in records if r.get("record_type") == "begin" and r.get("invocation_id") not in decided
    )
    return ShadowReadResult(
        tuple(records), corrupt, unmatched, path.with_suffix(".overflow").exists(),
    )


def prune_shadow_logs(layout: StateLayout, *, now: datetime, retention_days: int = SHADOW_RETENTION_DAYS) -> int:
    """Delete shadow files whose filename date is older than retention (UTC); anything else in
    the directory is left alone. Returns how many files were removed."""
    cutoff = now.astimezone(timezone.utc).date() - timedelta(days=retention_days)
    try:
        names = os.listdir(shadow_dir(layout))
    except FileNotFoundError:
        return 0
    removed = 0
    for name in names:
        match = _NAME.fullmatch(name)
        if match is None:
            continue
        try:
            file_day = datetime.strptime(match.group(1), "%Y%m%d").date()
        except ValueError:
            continue
        if file_day >= cutoff:
            continue
        try:
            os.unlink(shadow_dir(layout) / name)
            removed += 1
        except FileNotFoundError:
            pass
    return removed
