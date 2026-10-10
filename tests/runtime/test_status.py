import dataclasses
import json
from datetime import datetime, timedelta, timezone

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agent_context.runtime.status import (
    BASE_DELAY_SECONDS,
    HEARTBEAT_INTERVAL_SECONDS,
    HEARTBEAT_STALE_SECONDS,
    MAX_DELAY_SECONDS,
    StatusCorruptError,
    StatusFile,
    TrackOutcome,
    TrackState,
    backoff_delay,
    is_due,
    read_status,
    record_track_outcome,
    write_status,
)
from agent_context.runtime.statefiles import StateLayout

NOW = datetime(2026, 10, 8, 12, 0, 0, tzinfo=timezone.utc)


def _outcome(result, *, full_scope=True, reason=None, message=None, sources=()):
    return TrackOutcome(result=result, reason_code=reason, message=message, failed_sources=tuple(sources), full_scope=full_scope)


def _failing_track(failures, *, retry_in=100):
    return TrackState("failed", failures, NOW + timedelta(seconds=retry_in), "transaction_failed", "boom", ("src",))


def test_constants_match_the_ruled_contract():
    assert (BASE_DELAY_SECONDS, MAX_DELAY_SECONDS) == (30, 1800)
    assert (HEARTBEAT_INTERVAL_SECONDS, HEARTBEAT_STALE_SECONDS) == (5, 60)


@pytest.mark.parametrize(
    ("failures", "seconds"),
    [(0, 0), (-3, 0), (1, 30), (2, 60), (3, 120), (6, 960), (7, 1800), (8, 1800), (10**18, 1800), (-(10**18), 0)],
)
def test_backoff_delay_doubles_then_saturates_without_overflow(failures, seconds):
    assert backoff_delay(failures) == timedelta(seconds=seconds)


@given(st.integers(min_value=-(10**30), max_value=10**30), st.integers(min_value=0, max_value=10**6))
def test_backoff_delay_is_monotonic_and_bounded(n, extra):
    assert timedelta(0) <= backoff_delay(n) <= timedelta(seconds=MAX_DELAY_SECONDS)
    assert backoff_delay(n) <= backoff_delay(n + extra)


@pytest.mark.parametrize("result", ["partial", "failed"])
@pytest.mark.parametrize("name", ["full_sync", "incremental"])
def test_failure_increments_once_and_schedules_the_backoff(name, result):
    updated = record_track_outcome(
        _failing_track(2), name, _outcome(result, reason="incomplete_run", message="m", sources=("a", "b")), now=NOW,
    )
    assert updated.last_result == result
    assert updated.consecutive_failures == 3
    assert updated.next_retry_after == NOW + timedelta(seconds=120)
    assert (updated.last_reason_code, updated.last_message, updated.failed_sources) == ("incomplete_run", "m", ("a", "b"))


def test_first_failure_starts_the_count_at_one():
    updated = record_track_outcome(TrackState.initial(), "incremental", _outcome("failed", reason="transaction_failed"), now=NOW)
    assert (updated.consecutive_failures, updated.next_retry_after) == (1, NOW + timedelta(seconds=30))


@pytest.mark.parametrize("result", ["succeeded", "completed_with_errors"])
def test_full_scope_full_sync_success_clears_the_failure_state(result):
    updated = record_track_outcome(_failing_track(4), "full_sync", _outcome(result), now=NOW)
    assert updated == TrackState(result, 0, None, None, None, ())


@pytest.mark.parametrize("result", ["succeeded", "completed_with_errors"])
def test_partial_scope_full_sync_success_leaves_every_field_untouched(result):
    before = _failing_track(4)
    assert record_track_outcome(before, "full_sync", _outcome(result, full_scope=False), now=NOW) is before


@pytest.mark.parametrize("result", ["partial", "failed"])
def test_partial_scope_full_sync_failure_still_counts(result):
    updated = record_track_outcome(TrackState.initial(), "full_sync", _outcome(result, full_scope=False), now=NOW)
    assert updated.consecutive_failures == 1


@pytest.mark.parametrize("result", ["succeeded", "completed_with_errors"])
def test_incremental_success_clears_its_own_failure_state_regardless_of_scope(result):
    updated = record_track_outcome(_failing_track(3), "incremental", _outcome(result, full_scope=False), now=NOW)
    assert updated == TrackState(result, 0, None, None, None, ())


def test_incremental_success_does_not_touch_the_full_sync_track():
    status = dataclasses.replace(StatusFile.initial(), full_sync=_failing_track(3), incremental=_failing_track(2))
    cleared = record_track_outcome(status.incremental, "incremental", _outcome("succeeded", full_scope=False), now=NOW)
    updated = dataclasses.replace(status, incremental=cleared)
    assert updated.full_sync == status.full_sync
    assert updated.incremental.consecutive_failures == 0


def test_a_success_between_two_failures_restarts_the_count():
    track = record_track_outcome(TrackState.initial(), "incremental", _outcome("failed"), now=NOW)
    track = record_track_outcome(track, "incremental", _outcome("failed"), now=NOW)
    assert track.consecutive_failures == 2
    track = record_track_outcome(track, "incremental", _outcome("succeeded"), now=NOW)
    track = record_track_outcome(track, "incremental", _outcome("failed"), now=NOW)
    assert track.consecutive_failures == 1


@pytest.mark.parametrize("before", [-5, 0, 10**30])
def test_one_call_never_adds_more_than_one_failure_and_stays_bounded(before):
    updated = record_track_outcome(_failing_track(before), "full_sync", _outcome("failed"), now=NOW)
    assert updated.consecutive_failures == min(max(before, 0) + 1, 1_000_000)
    assert updated.next_retry_after is not None
    assert updated.next_retry_after - NOW <= timedelta(seconds=MAX_DELAY_SECONDS)


def test_record_track_outcome_rejects_an_unknown_track():
    with pytest.raises(ValueError):
        record_track_outcome(TrackState.initial(), "other", _outcome("failed"), now=NOW)  # type: ignore[arg-type]


def _track_due_at(offset_seconds):
    return TrackState("failed", 1, NOW + timedelta(seconds=offset_seconds), None, None, ())


def test_is_due_without_a_deadline():
    assert is_due(TrackState.initial(), NOW)


@pytest.mark.parametrize(
    ("offset", "expected"),
    [(-60, True), (0, True), (1, False), (MAX_DELAY_SECONDS - 1, False), (MAX_DELAY_SECONDS, False), (MAX_DELAY_SECONDS + 1, True), (10**8, True)],
)
def test_is_due_boundaries_including_a_deadline_too_far_in_the_future(offset, expected):
    assert is_due(_track_due_at(offset), NOW) is expected


def test_is_due_exactly_at_the_cap_is_not_due_but_one_microsecond_later_is():
    track = TrackState("failed", 1, NOW + timedelta(seconds=MAX_DELAY_SECONDS, microseconds=1), None, None, ())
    assert is_due(track, NOW) is True
    assert is_due(dataclasses.replace(track, next_retry_after=NOW + timedelta(seconds=MAX_DELAY_SECONDS)), NOW) is False


def test_is_due_never_changes_the_failure_count_for_a_future_timestamp():
    track = _track_due_at(10**8)
    is_due(track, NOW)
    assert track.consecutive_failures == 1


def test_status_round_trips_through_the_file(layout):
    status = StatusFile(
        run_id="r1", state="running", operation="reconcile", started_at=NOW, heartbeat_at=NOW + timedelta(seconds=5),
        status_generation=7, full_sync=_failing_track(2), incremental=TrackState("succeeded", 0, None, None, None, ()),
    )
    write_status(layout, status)
    assert read_status(layout) == status
    assert [p.name for p in layout.root.iterdir() if p.is_file()] == ["status.json"]


def test_ordinary_non_ascii_text_is_written_and_read_back_unchanged(layout):
    text = "壞掉了 \u00e9 \U0001f600 \u2028"
    track = TrackState("failed", 1, NOW, text, text, (text,))
    status = StatusFile("r1", "idle", "reconcile", None, None, 3, track, TrackState.initial())

    write_status(layout, status)

    assert read_status(layout) == status
    assert "壞掉了".encode("utf-8") in layout.status.read_bytes()  # ensure_ascii stays off


def test_lone_surrogates_in_any_free_form_field_become_replacement_characters(layout):
    bad = "x\ud800y\udfffz 中文"
    clean = "x\ufffdy\ufffdz 中文"
    track = TrackState("failed", 1, NOW, bad, bad, (bad, "ok"))
    status = StatusFile(bad, "running", bad, NOW, NOW, 3, track, track)

    write_status(layout, status)

    back = read_status(layout)
    expected_track = TrackState("failed", 1, NOW, clean, clean, (clean, "ok"))
    assert back == StatusFile(clean, "running", clean, NOW, NOW, 3, expected_track, expected_track)


def test_a_failure_outcome_with_a_surrogate_message_is_recorded_and_writable(layout):
    outcome = _outcome("failed", reason="weird\ud800", message="bad \udc80 text", sources=("s\ud800",))

    track = record_track_outcome(TrackState.initial(), "full_sync", outcome, now=NOW)
    write_status(layout, StatusFile(None, "idle", None, None, None, 1, track, TrackState.initial()))

    back = read_status(layout).full_sync
    assert (back.last_reason_code, back.last_message, back.failed_sources) == ("weird\ufffd", "bad \ufffd text", ("s\ufffd",))
    assert back.consecutive_failures == 1


def test_read_status_returns_none_when_the_file_does_not_exist(tmp_path):
    layout = StateLayout(tmp_path / "state")
    assert read_status(layout) is None
    assert not layout.root.exists()


def test_initial_status_is_idle_with_empty_tracks():
    initial = StatusFile.initial()
    assert (initial.state, initial.status_generation, initial.run_id) == ("idle", 0, None)
    assert initial.full_sync == initial.incremental == TrackState.initial()


def _valid_payload():
    track = {
        "last_result": None, "consecutive_failures": 0, "next_retry_after": None,
        "last_reason_code": None, "last_message": None, "failed_sources": [],
    }
    return {
        "run_id": None, "state": "idle", "operation": None, "started_at": None, "heartbeat_at": None,
        "status_generation": 0, "full_sync": dict(track), "incremental": dict(track),
    }


def _with(**changes):
    payload = _valid_payload()
    payload.update(changes)
    return payload


def _track_with(**changes):
    track = dict(_valid_payload()["full_sync"])
    track.update(changes)
    return track


def test_a_valid_hand_written_payload_is_accepted(layout):
    layout.status.write_text(json.dumps(_valid_payload()), encoding="utf-8")
    assert read_status(layout) == StatusFile.initial()


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b'{"run_id": null, "state": "idle"',
        b"[]",
        b"null",
        b"\xff\xfe not utf-8",
    ],
)
def test_unparseable_files_are_corrupt(layout, raw):
    layout.status.write_bytes(raw)
    with pytest.raises(StatusCorruptError):
        read_status(layout)


def _payloads_that_must_be_corrupt():
    missing_track = _valid_payload()
    del missing_track["full_sync"]
    missing_field = _valid_payload()
    del missing_field["incremental"]["consecutive_failures"]
    return {
        "missing top-level key": missing_track,
        "missing track field": missing_field,
        "unknown state": _with(state="paused"),
        "failures as string": _with(full_sync=_track_with(consecutive_failures="3")),
        "failures as bool": _with(full_sync=_track_with(consecutive_failures=True)),
        "generation as float": _with(status_generation=1.5),
        "naive heartbeat": _with(state="running", heartbeat_at="2026-10-08T00:00:00"),
        "naive retry deadline": _with(full_sync=_track_with(next_retry_after="2026-10-08T00:00:00")),
        "unparseable timestamp": _with(started_at="yesterday"),
        "unknown last_result": _with(full_sync=_track_with(last_result="exploded")),
        "sources not a list": _with(full_sync=_track_with(failed_sources="a")),
        "sources with non-string": _with(full_sync=_track_with(failed_sources=[1])),
        "running without heartbeat": _with(state="running"),
        "run_id as number": _with(run_id=5),
    }


@pytest.mark.parametrize("case", sorted(_payloads_that_must_be_corrupt()))
def test_structurally_invalid_status_is_corrupt(layout, case):
    layout.status.write_text(json.dumps(_payloads_that_must_be_corrupt()[case]), encoding="utf-8")
    with pytest.raises(StatusCorruptError):
        read_status(layout)


def test_a_directory_in_place_of_the_file_is_corrupt_not_a_crash(layout):
    layout.status.mkdir()
    with pytest.raises(StatusCorruptError):
        read_status(layout)


def test_extreme_integers_are_readable_and_stay_bounded(layout):
    layout.status.write_text(
        json.dumps(_with(full_sync=_track_with(consecutive_failures=10**30), incremental=_track_with(consecutive_failures=-7))),
        encoding="utf-8",
    )
    status = read_status(layout)
    assert status.full_sync.consecutive_failures == 10**30
    assert backoff_delay(status.full_sync.consecutive_failures) == timedelta(seconds=MAX_DELAY_SECONDS)
    assert backoff_delay(status.incremental.consecutive_failures) == timedelta(0)


@pytest.mark.parametrize("field", ["started_at", "heartbeat_at"])
def test_write_status_refuses_a_naive_timestamp_even_when_the_local_zone_is_not_utc(layout, taipei_tz, field):
    status = dataclasses.replace(StatusFile.initial(), **{field: datetime(2026, 10, 8)})
    with pytest.raises(ValueError):
        write_status(layout, status)
    assert not layout.status.exists()


def test_write_status_refuses_a_naive_retry_deadline_in_a_track(layout, taipei_tz):
    track = TrackState("failed", 1, datetime(2026, 10, 8), None, None, ())
    with pytest.raises(ValueError):
        write_status(layout, dataclasses.replace(StatusFile.initial(), full_sync=track))
    assert not layout.status.exists()


def test_aware_timestamps_round_trip_unchanged_under_a_non_utc_local_zone(layout, taipei_tz):
    status = dataclasses.replace(StatusFile.initial(), started_at=NOW, heartbeat_at=NOW, state="running")
    write_status(layout, status)
    assert '"started_at": "2026-10-08T12:00:00+00:00"' in layout.status.read_text(encoding="utf-8")
    assert read_status(layout) == status
