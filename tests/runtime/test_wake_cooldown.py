"""The cooldown token (spec 6.4): an ordinary token with `cooldown: true`, installed by a
worker that could not record its outcome, honoured by try_launch with its own outcome."""
import fcntl
import json
import os
from datetime import timedelta

import pytest

from agent_context.config.models import WakeSettings
from agent_context.runtime.statefiles import format_utc
from agent_context.runtime.wake import install_cooldown, read_token, release_own_token, try_launch

WAKE = WakeSettings()


def _write_token(layout, clock, *, token_id="t-1", extra=None, age=0):
    payload = {"token_id": token_id, "owner_pid": 1234, "created_at": format_utc(clock.now() - timedelta(seconds=age))}
    layout.wake_token.write_text(json.dumps({**payload, **(extra or {})}), encoding="utf-8")


@pytest.mark.parametrize(
    ("extra", "expected"),
    [({}, False), ({"cooldown": False}, False), ({"cooldown": True}, True), ({"cooldown": "yes"}, None), ({"cooldown": 1}, None)],
)
def test_the_cooldown_field_is_optional_and_only_a_boolean_counts(layout, clock, extra, expected):
    _write_token(layout, clock, extra=extra)

    token = read_token(layout)

    assert (token.cooldown if token is not None else None) == expected


def test_a_live_cooldown_is_reported_as_a_cooldown_and_spawns_nothing(layout, clock, spawner):
    _write_token(layout, clock, extra={"cooldown": True})
    before = layout.wake_token.read_bytes()

    assert try_launch(layout, WAKE, spawner, clock=clock) == "cooldown"

    assert spawner.calls == [] and layout.wake_token.read_bytes() == before


def test_a_live_worker_token_is_still_already_pending(layout, clock, spawner):
    _write_token(layout, clock)

    assert try_launch(layout, WAKE, spawner, clock=clock) == "already_pending"


@pytest.mark.parametrize("age", [0, 59, 60])
def test_a_cooldown_is_still_valid_up_to_and_including_stale_seconds(layout, clock, spawner, age):
    _write_token(layout, clock, extra={"cooldown": True})
    clock.advance(age)

    assert try_launch(layout, WAKE, spawner, clock=clock) == "cooldown"
    assert spawner.calls == []


def test_a_cooldown_older_than_stale_seconds_is_replaced_by_a_worker_token_and_a_worker_is_spawned(layout, clock, spawner):
    _write_token(layout, clock, token_id="old", extra={"cooldown": True})
    clock.advance(60.001)

    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawned"

    token = read_token(layout)
    assert token.token_id == spawner.calls[0] != "old"
    assert token.cooldown is False
    assert "cooldown" not in json.loads(layout.wake_token.read_bytes())


def test_a_cooldown_stamped_in_the_future_beyond_stale_seconds_is_not_trusted(layout, clock, spawner):
    _write_token(layout, clock, extra={"cooldown": True}, age=-61)

    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawned"


def test_installing_a_cooldown_writes_a_fresh_flagged_token(layout, clock):
    assert install_cooldown(layout, WAKE, clock=clock) is True

    token = read_token(layout)
    assert token.cooldown is True
    assert token.created_at == clock.now() and token.owner_pid == os.getpid()
    assert len(token.token_id) == 32
    assert sorted(path.name for path in layout.root.iterdir() if path.is_file()) == ["wake.lock", "wake.token"]


def test_a_cooldown_never_overwrites_another_live_token(layout, clock):
    _write_token(layout, clock, token_id="other", age=10)
    before = layout.wake_token.read_bytes()
    lines = []

    assert install_cooldown(layout, WAKE, clock=clock, own_token_id="mine", log=lines.append) is False

    assert layout.wake_token.read_bytes() == before
    assert len(lines) == 1 and "token other is still live" in lines[0]


def test_a_cooldown_does_not_overwrite_a_live_cooldown_either(layout, clock):
    _write_token(layout, clock, token_id="first", extra={"cooldown": True}, age=10)
    before = layout.wake_token.read_bytes()

    assert install_cooldown(layout, WAKE, clock=clock) is False
    assert layout.wake_token.read_bytes() == before


def test_a_stale_token_is_replaced(layout, clock):
    _write_token(layout, clock, token_id="old", age=61)

    assert install_cooldown(layout, WAKE, clock=clock) is True
    assert read_token(layout).token_id != "old" and read_token(layout).cooldown is True


def test_the_callers_own_token_is_replaced_even_while_it_is_live(layout, clock):
    _write_token(layout, clock, token_id="mine", age=1)

    assert install_cooldown(layout, WAKE, clock=clock, own_token_id="mine") is True

    token = read_token(layout)
    assert token.token_id != "mine" and token.cooldown is True


def test_releasing_the_original_token_afterwards_leaves_the_cooldown_alone(layout, clock):
    _write_token(layout, clock, token_id="mine", age=1)
    install_cooldown(layout, WAKE, clock=clock, own_token_id="mine")
    cooldown = layout.wake_token.read_bytes()

    release_own_token(layout, "mine")

    assert layout.wake_token.read_bytes() == cooldown


def test_a_guard_that_stays_busy_means_no_cooldown_and_no_exception(layout, clock):
    lines = []
    with open(layout.wake_lock, "a+") as holder:
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
        assert install_cooldown(layout, WAKE, clock=clock, log=lines.append) is False

    assert not layout.wake_token.exists()
    assert lines == ["cannot install a cooldown: the wake guard stayed busy"]


def test_a_token_that_cannot_be_written_means_no_cooldown_and_no_exception(layout, clock):
    layout.wake_token.mkdir()
    lines = []

    assert install_cooldown(layout, WAKE, clock=clock, log=lines.append) is False

    assert len(lines) == 1 and lines[0].startswith("cannot install a cooldown: ")


def test_installing_a_cooldown_touches_no_other_state_file(layout, clock):
    layout.status.write_text('{"keep": "me"}', encoding="utf-8")

    install_cooldown(layout, WAKE, clock=clock)

    assert layout.status.read_text(encoding="utf-8") == '{"keep": "me"}'
    assert sorted(path.name for path in layout.root.iterdir() if path.is_file()) == [
        "status.json", "wake.lock", "wake.token",
    ]
