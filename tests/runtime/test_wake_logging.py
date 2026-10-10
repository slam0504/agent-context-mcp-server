"""try_launch reports a failed spawn and a failed cleanup to the caller's logger instead of
swallowing them (Part A left both silent; the launcher and coordinator own the log)."""
from agent_context.config.models import WakeSettings
from agent_context.runtime import wake
from agent_context.runtime.wake import read_token, try_launch

WAKE = WakeSettings()


def test_a_failed_spawn_is_logged_and_the_outcome_is_unchanged(layout, clock):
    lines: list[str] = []

    def spawner(token_id):
        raise OSError("no such interpreter")

    assert try_launch(layout, WAKE, spawner, clock=clock, log=lines.append) == "spawn_failed"
    assert len(lines) == 1
    assert "no such interpreter" in lines[0]
    assert read_token(layout) is None


def test_a_failed_cleanup_after_a_failed_spawn_is_logged_separately(layout, clock, monkeypatch):
    lines: list[str] = []

    def spawner(token_id):
        raise RuntimeError("spawn failed")

    def broken_cleanup(layout, token_id, *, wait_seconds):
        raise PermissionError("cannot unlink wake.token")

    monkeypatch.setattr(wake, "_release_launcher_token", broken_cleanup)

    assert try_launch(layout, WAKE, spawner, clock=clock, log=lines.append) == "spawn_failed"
    assert len(lines) == 2
    assert "spawn failed" in lines[0]
    assert "cannot unlink wake.token" in lines[1]
    assert read_token(layout) is not None


def test_nothing_is_logged_when_the_spawn_succeeds(layout, clock):
    lines: list[str] = []
    assert try_launch(layout, WAKE, lambda token_id: None, clock=clock, log=lines.append) == "spawned"
    assert lines == []


def test_log_is_optional(layout, clock):
    def spawner(token_id):
        raise OSError("x")

    assert try_launch(layout, WAKE, spawner, clock=clock) == "spawn_failed"
