"""status.json: the only home of the full_sync / incremental track state (spec 6.6-6.8).

TrackOutcome is this package's own snapshot of a run's result, so this module never imports
the sync core; the coordinator converts a RunResult into one.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Literal

from agent_context.runtime.statefiles import (
    StateLayout,
    atomic_write_json,
    format_utc,
    parse_utc,
    read_regular_file,
    require_utc,
)

TrackName = Literal["full_sync", "incremental"]
TrackResult = Literal["succeeded", "completed_with_errors", "partial", "failed"]

BASE_DELAY_SECONDS = 30
MAX_DELAY_SECONDS = 1800
HEARTBEAT_INTERVAL_SECONDS = 5
HEARTBEAT_STALE_SECONDS = 60

# A damaged status.json can carry any integer; keep the stored counter small enough that
# nothing downstream ever does arithmetic on an absurd value.
_MAX_FAILURE_COUNT = 1_000_000
_RESULTS = ("succeeded", "completed_with_errors", "partial", "failed")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


@dataclass(frozen=True)
class TrackOutcome:
    result: TrackResult
    reason_code: str | None
    message: str | None
    failed_sources: tuple[str, ...]
    full_scope: bool


@dataclass(frozen=True)
class TrackState:
    last_result: str | None
    consecutive_failures: int
    next_retry_after: datetime | None
    last_reason_code: str | None
    last_message: str | None
    failed_sources: tuple[str, ...]

    @classmethod
    def initial(cls) -> TrackState:
        return cls(None, 0, None, None, None, ())


@dataclass(frozen=True)
class StatusFile:
    run_id: str | None
    state: Literal["idle", "running"]
    operation: str | None
    started_at: datetime | None
    heartbeat_at: datetime | None
    status_generation: int
    full_sync: TrackState
    incremental: TrackState

    @classmethod
    def initial(cls) -> StatusFile:
        return cls(None, "idle", None, None, None, 0, TrackState.initial(), TrackState.initial())

    @classmethod
    def rebuilt(cls, now: datetime) -> StatusFile:
        """What a writer writes over a status.json that was read but could not be parsed (spec 6.7).
        Both tracks start over, and status_generation is seeded with the UTC Unix epoch in
        microseconds instead of restarting at 0 or 1: the generation is only monotonic within one
        valid status lineage, and a restart from a small number would reuse notice_keys that
        readers have already shown. A microsecond seed is very likely unique per rebuild without
        claiming to exceed the unreadable value, and stays below the JSON safe-integer limit
        (2**53 - 1) until the year 2255."""
        seed = (require_utc(now) - _EPOCH) // timedelta(microseconds=1)
        return replace(cls.initial(), status_generation=seed)


class StatusCorruptError(ValueError):
    """status.json exists but cannot be trusted (spec 6.7: observed as failed/status_corrupt)."""


class StatusUnreadableError(StatusCorruptError):
    """status.json could not be read at all (EACCES, EIO, ...): its content is unknown, not
    known to be damaged. A writer must not replace it with the initial state, which would
    forget every backoff; only a file that was read and failed to parse is rebuilt."""


def backoff_delay(consecutive_failures: int) -> timedelta:
    if consecutive_failures <= 0:
        return timedelta(0)
    exponent = consecutive_failures - 1
    # 30 * 2**6 already exceeds the cap; refusing larger exponents keeps a corrupt counter
    # from asking Python to build an enormous integer.
    if exponent >= 63:
        return timedelta(seconds=MAX_DELAY_SECONDS)
    return timedelta(seconds=min(BASE_DELAY_SECONDS * (1 << exponent), MAX_DELAY_SECONDS))


def is_due(track: TrackState, now: datetime) -> bool:
    if track.next_retry_after is None:
        return True
    remaining = track.next_retry_after - now
    if remaining <= timedelta(0):
        return True
    # A deadline further away than any backoff we could have scheduled means the clock moved
    # back or the value is damaged; waiting it out would block the track indefinitely.
    return remaining > timedelta(seconds=MAX_DELAY_SECONDS)


def record_track_outcome(track: TrackState, name: TrackName, outcome: TrackOutcome, *, now: datetime) -> TrackState:
    if name not in ("full_sync", "incremental"):
        raise ValueError(f"unknown track {name!r}")
    if outcome.result in ("succeeded", "completed_with_errors"):
        # A partial-scope reconcile says nothing about the whole index, so it must neither
        # clear nor hide an earlier full_sync failure (spec 6.6).
        if name == "full_sync" and not outcome.full_scope:
            return track
        return TrackState(outcome.result, 0, None, None, None, ())
    failures = min(max(track.consecutive_failures, 0) + 1, _MAX_FAILURE_COUNT)
    return TrackState(
        last_result=outcome.result,
        consecutive_failures=failures,
        next_retry_after=now + backoff_delay(failures),
        last_reason_code=outcome.reason_code,
        last_message=outcome.message,
        failed_sources=outcome.failed_sources,
    )


_SURROGATES = re.compile("[\ud800-\udfff]")


def _clean(text: str | None) -> str | None:
    """status.json is strict UTF-8 (ensure_ascii stays off so Chinese stays readable), and a
    lone surrogate cannot be encoded: one in a core's message would fail the final status write
    and leave `running` behind. Every free-form string is cleaned here, at the serialization
    boundary; everything else, emoji included, passes through byte for byte."""
    return None if text is None else _SURROGATES.sub("\ufffd", text)


def _track_to_dict(track: TrackState) -> dict[str, object]:
    return {
        "last_result": track.last_result,
        "consecutive_failures": track.consecutive_failures,
        "next_retry_after": None if track.next_retry_after is None else format_utc(track.next_retry_after),
        "last_reason_code": _clean(track.last_reason_code),
        "last_message": _clean(track.last_message),
        "failed_sources": [_clean(source) for source in track.failed_sources],
    }


def _status_to_dict(status: StatusFile) -> dict[str, object]:
    return {
        "run_id": _clean(status.run_id),
        "state": status.state,
        "operation": _clean(status.operation),
        "started_at": None if status.started_at is None else format_utc(status.started_at),
        "heartbeat_at": None if status.heartbeat_at is None else format_utc(status.heartbeat_at),
        "status_generation": status.status_generation,
        "full_sync": _track_to_dict(status.full_sync),
        "incremental": _track_to_dict(status.incremental),
    }


def _int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"expected an integer, got {value!r}")
    return value


def _opt_str(value: object) -> str | None:
    if value is not None and not isinstance(value, str):
        raise ValueError(f"expected a string or null, got {value!r}")
    return value


def _opt_time(value: object) -> datetime | None:
    return None if value is None else parse_utc(value)


def _track_from_dict(data: object) -> TrackState:
    if not isinstance(data, dict):
        raise ValueError("track must be an object")
    last_result = _opt_str(data["last_result"])
    if last_result is not None and last_result not in _RESULTS:
        raise ValueError(f"unknown last_result {last_result!r}")
    sources = data["failed_sources"]
    if not isinstance(sources, list) or not all(isinstance(item, str) for item in sources):
        raise ValueError("failed_sources must be a list of strings")
    return TrackState(
        last_result=last_result,
        consecutive_failures=_int(data["consecutive_failures"]),
        next_retry_after=_opt_time(data["next_retry_after"]),
        last_reason_code=_opt_str(data["last_reason_code"]),
        last_message=_opt_str(data["last_message"]),
        failed_sources=tuple(sources),
    )


def _status_from_dict(data: object) -> StatusFile:
    if not isinstance(data, dict):
        raise ValueError("status must be an object")
    state = data["state"]
    if state not in ("idle", "running"):
        raise ValueError(f"unknown state {state!r}")
    status = StatusFile(
        run_id=_opt_str(data["run_id"]),
        state=state,
        operation=_opt_str(data["operation"]),
        started_at=_opt_time(data["started_at"]),
        heartbeat_at=_opt_time(data["heartbeat_at"]),
        status_generation=_int(data["status_generation"]),
        full_sync=_track_from_dict(data["full_sync"]),
        incremental=_track_from_dict(data["incremental"]),
    )
    if status.state == "running" and status.heartbeat_at is None:
        raise ValueError("a running status must carry heartbeat_at")
    return status


def read_status(layout: StateLayout) -> StatusFile | None:
    try:
        raw = read_regular_file(layout.status)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise StatusUnreadableError(f"cannot read {layout.status}: {exc}") from exc
    try:
        return _status_from_dict(json.loads(raw))
    except (ValueError, KeyError, RecursionError) as exc:
        raise StatusCorruptError(f"cannot parse {layout.status}: {exc!r}") from exc


def write_status(layout: StateLayout, status: StatusFile) -> None:
    atomic_write_json(layout.status, _status_to_dict(status))


def read_status_lenient(layout: StateLayout) -> StatusFile | None:
    """For callers that only decide whether to wake a worker (launchers, the re-check after a
    run): an absent, damaged or unreadable status.json all mean "no usable backoff", so both
    tracks count as due (spec 6.3)."""
    try:
        return read_status(layout)
    except StatusCorruptError:
        return None
