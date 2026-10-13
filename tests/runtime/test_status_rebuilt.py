"""StatusFile.rebuilt: the state a writer writes over a status.json it could read but not
parse (spec 6.7)."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from agent_context.runtime.status import StatusFile, TrackState, read_status, write_status

T = datetime(2026, 10, 8, 0, 0, 0, 123456, tzinfo=timezone.utc)
SAFE_INTEGER = 2**53 - 1


def test_the_generation_is_seeded_with_the_utc_epoch_in_microseconds():
    assert StatusFile.rebuilt(T).status_generation == 1_791_417_600_123_456


def test_the_seed_is_microseconds_not_seconds_and_not_one():
    seed = StatusFile.rebuilt(T).status_generation
    assert seed > 10**15
    assert seed != int(T.timestamp())
    assert seed not in (0, 1)


def test_an_aware_time_in_another_zone_names_the_same_instant():
    taipei = T.astimezone(timezone(timedelta(hours=8)))
    assert StatusFile.rebuilt(taipei) == StatusFile.rebuilt(T)


def test_a_naive_time_is_refused_instead_of_being_read_as_local_time():
    with pytest.raises(ValueError):
        StatusFile.rebuilt(T.replace(tzinfo=None))


def test_two_rebuilds_a_microsecond_apart_get_different_seeds():
    later = T + timedelta(microseconds=1)
    assert StatusFile.rebuilt(later).status_generation == StatusFile.rebuilt(T).status_generation + 1


def test_the_seed_stays_below_the_json_safe_integer_limit_for_two_centuries():
    far_future = datetime(2254, 12, 31, tzinfo=timezone.utc)
    assert StatusFile.rebuilt(far_future).status_generation < SAFE_INTEGER


def test_both_tracks_start_over_and_nothing_else_is_filled_in():
    rebuilt = StatusFile.rebuilt(T)
    initial = StatusFile.initial()
    assert rebuilt.full_sync == TrackState.initial() and rebuilt.incremental == TrackState.initial()
    assert (rebuilt.run_id, rebuilt.state, rebuilt.operation, rebuilt.started_at, rebuilt.heartbeat_at) == (
        initial.run_id, initial.state, initial.operation, initial.started_at, initial.heartbeat_at,
    )


def test_the_rebuilt_status_survives_a_write_and_a_read_as_a_plain_json_integer(layout):
    write_status(layout, StatusFile.rebuilt(T))

    assert read_status(layout) == StatusFile.rebuilt(T)
    assert json.loads(layout.status.read_bytes())["status_generation"] == 1_791_417_600_123_456
