"""Fixed interleavings of claim / reset / prune / release, injected through the private
`_between_claim_steps` seam (Plan 4 Task 2, D13, D21)."""
import os
import shutil
from datetime import datetime, timezone

import pytest

from agent_context.hooks import sessions
from agent_context.hooks.sessions import (
    claim_hint,
    prune_sessions,
    reset_session,
    session_dir,
    sessions_root,
)
from agent_context.runtime.statefiles import StateLayout

FAR_FUTURE = datetime(2100, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def layout(tmp_path):
    return StateLayout(tmp_path / "state")


def _marker(layout, session_id="s", key="k"):
    return session_dir(layout, session_id) / "hints" / f"{key}.seen"


def _inject(monkeypatch, step, action):
    fired = []

    def seam(name):
        if name == step and not fired:
            fired.append(name)
            action()

    monkeypatch.setattr(sessions, "_between_claim_steps", seam)
    return fired


def test_old_release_after_reset_does_not_delete_new_generation_marker(layout):
    a = claim_hint(layout, "s", "k")
    assert a is not None
    reset_session(layout, "s")
    b = claim_hint(layout, "s", "k")
    assert b is not None

    a.release()

    assert _marker(layout).exists()
    assert a.closed
    b.keep()


def test_old_release_after_prune_does_not_delete_new_generation_marker(layout):
    a = claim_hint(layout, "s", "k")
    assert a is not None
    assert prune_sessions(layout, now=FAR_FUTURE) == 1
    b = claim_hint(layout, "s", "k")
    assert b is not None

    a.release()

    assert _marker(layout).exists()
    b.keep()


def test_reset_between_mkdir_and_dir_open_retries_or_skips(layout, monkeypatch):
    fired = _inject(monkeypatch, "after_mkdir", lambda: reset_session(layout, "s"))

    claim = claim_hint(layout, "s", "k")

    assert fired == ["after_mkdir"]
    assert claim is not None and _marker(layout).exists()
    claim.keep()


def test_persistent_disappearance_gives_up_with_none(layout, monkeypatch):
    monkeypatch.setattr(sessions, "_between_claim_steps", lambda step: reset_session(layout, "s") if step == "after_mkdir" else None)

    assert claim_hint(layout, "s", "k") is None


def test_claim_into_a_trashed_generation_is_released_harmlessly(layout, monkeypatch):
    trashed = []

    def reset_keeping_trash():
        # Rename without deleting, so the opened directory still exists as .trash-* when the marker lands.
        directory = session_dir(layout, "s")
        trash = sessions_root(layout) / ".trash-aaaaaaaaaaaaaaaa"
        os.rename(directory, trash)
        trashed.append(trash)

    _inject(monkeypatch, "after_dir_open", reset_keeping_trash)

    a = claim_hint(layout, "s", "k")

    assert a is not None
    assert (trashed[0] / "hints" / "k.seen").exists()  # the marker went into the old generation
    assert not _marker(layout).exists()
    shutil.rmtree(trashed[0])
    a.release()  # the directory is gone; must not raise
    assert a.closed


def test_second_release_does_not_touch_a_reused_fd_number(layout, tmp_path):
    c = claim_hint(layout, "s", "k")
    assert c is not None
    n = c._dir_fd
    c.release()
    new_file = tmp_path / "other.txt"
    fd = os.open(new_file, os.O_WRONLY | os.O_CREAT)
    try:
        if fd != n:
            os.dup2(fd, n)
            os.close(fd)
            fd = n
        before = os.fstat(n)

        c.release()

        after = os.fstat(n)
        assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
        assert os.write(n, b"still open") == len(b"still open")
    finally:
        os.close(fd)


def test_release_after_keep_is_a_no_op_and_keeps_the_marker(layout, tmp_path):
    c = claim_hint(layout, "s", "k")
    assert c is not None
    n = c._dir_fd
    c.keep()
    fd = os.open(tmp_path / "other.txt", os.O_WRONLY | os.O_CREAT)
    try:
        if fd != n:
            os.dup2(fd, n)
            os.close(fd)
            fd = n
        before = os.fstat(n)

        c.release()

        after = os.fstat(n)
        assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
        assert os.write(n, b"x") == 1
    finally:
        os.close(fd)
    assert _marker(layout).exists()


def test_closed_reports_the_state(layout):
    released = claim_hint(layout, "s", "a")
    kept = claim_hint(layout, "s", "b")
    assert released is not None and kept is not None
    assert not released.closed and not kept.closed

    released.release()
    kept.keep()

    assert released.closed and kept.closed
    assert not _marker(layout, key="a").exists()
    assert _marker(layout, key="b").exists()
