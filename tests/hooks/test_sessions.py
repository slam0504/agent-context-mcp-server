"""Per-session markers: claiming, permissions, reset, touch and prune (Plan 4 Task 2, D12/D13)."""
import os
import stat
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from agent_context.hooks import sessions
from agent_context.hooks.sessions import (
    SESSION_DIR_TTL_SECONDS,
    claim_hint,
    claim_notice,
    hint_key,
    notice_marker_key,
    prune_sessions,
    reset_session,
    session_dir,
    sessions_root,
    touch_session,
)
from agent_context.runtime.statefiles import StateLayout

NOW = datetime(2026, 11, 20, 12, 0, 0, tzinfo=timezone.utc)
DAY = 24 * 3600
SRC = str(Path(__file__).resolve().parents[2] / "src")


def _layout(tmp_path):
    return StateLayout(tmp_path / "state")


def _set_mtime(path, when):
    os.utime(path, (when.timestamp(), when.timestamp()))


def _make_session(layout, session_id, *, age_days):
    """A session directory with a hint marker, every mtime set to `age_days` before NOW."""
    claim = claim_hint(layout, session_id, "k")
    assert claim is not None
    claim.keep()
    directory = session_dir(layout, session_id)
    when = NOW - timedelta(days=age_days)
    for path in (directory / "hints" / "k.seen", directory / "hints", directory / "notices", directory):
        if path.exists():
            _set_mtime(path, when)
    return directory


def test_platform_supports_dir_fd_for_open_and_unlink():
    assert os.open in os.supports_dir_fd
    assert os.unlink in os.supports_dir_fd


def test_key_helpers_are_hex_sha256_of_the_documented_payloads():
    assert len(hint_key("src", "a.md", "h")) == 64
    assert hint_key("src", "a.md", "h") != hint_key("src", "a.md", "h2")
    assert hint_key("來源", "文件.md", "h") == hint_key("來源", "文件.md", "h")
    assert notice_marker_key((1, "x", None)) != notice_marker_key((None, "x", None))
    assert len(notice_marker_key((None, "x", "y"))) == 64


def test_claim_hint_succeeds_once_then_reports_seen(tmp_path):
    layout = _layout(tmp_path)

    first = claim_hint(layout, "s1", "k")
    assert first is not None and not first.closed and first.name == "k.seen"
    assert (session_dir(layout, "s1") / "hints" / "k.seen").exists()
    assert claim_hint(layout, "s1", "k") is None
    assert claim_hint(layout, "s2", "k") is not None  # another session is independent
    assert claim_notice(layout, "s1", "k") is not None  # hints and notices are separate namespaces
    first.keep()


_CHILD = """
import os, sys, time
from pathlib import Path
from agent_context.hooks.sessions import claim_hint
from agent_context.runtime.statefiles import StateLayout
start = Path(sys.argv[2])
while not start.exists():
    time.sleep(0.0005)
claim = claim_hint(StateLayout(Path(sys.argv[1])), "shared", "k")
print("won" if claim is not None else "lost")
"""


def test_concurrent_claims_have_exactly_one_winner(tmp_path):
    state, start = tmp_path / "state", tmp_path / "go"
    env = {**os.environ, "PYTHONPATH": SRC}
    procs = [
        subprocess.Popen([sys.executable, "-c", _CHILD, str(state), str(start)], env=env, stdout=subprocess.PIPE, text=True)
        for _ in range(8)
    ]
    time.sleep(1.0)  # let every child finish importing and sit in the wait loop
    start.touch()
    results = []
    for proc in procs:
        out, _ = proc.communicate(timeout=60)
        assert proc.returncode == 0
        results.append(out.strip())

    assert sorted(results) == ["lost"] * 7 + ["won"]


def test_session_dir_name_is_hash_not_raw_id(tmp_path):
    layout = _layout(tmp_path)

    claim = claim_hint(layout, "../../x", "k")
    assert claim is not None
    claim.keep()

    directory = session_dir(layout, "../../x")
    assert directory.parent == sessions_root(layout) == layout.root / "sessions"
    assert len(directory.name) == 64 and set(directory.name) <= set("0123456789abcdef")
    assert directory.is_dir()
    assert [p.name for p in layout.root.iterdir()] == ["sessions"]
    assert not (tmp_path / "x").exists()


def test_marker_and_dir_permissions(tmp_path):
    layout = _layout(tmp_path)

    claim = claim_hint(layout, "s", "k")
    assert claim is not None
    claim.keep()
    directory = session_dir(layout, "s")

    assert stat.S_IMODE((directory / "hints" / "k.seen").stat().st_mode) == 0o600
    for path in (sessions_root(layout), directory, directory / "hints"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700


def test_reset_session_removes_markers_and_allows_new_claim(tmp_path):
    layout = _layout(tmp_path)
    first = claim_hint(layout, "s", "k")
    assert first is not None
    first.keep()
    assert claim_hint(layout, "s", "k") is None

    reset_session(layout, "s")

    assert not session_dir(layout, "s").exists()
    assert [p.name for p in sessions_root(layout).iterdir()] == []  # no .trash left behind
    again = claim_hint(layout, "s", "k")
    assert again is not None
    again.keep()


def test_reset_missing_session_is_a_no_op(tmp_path):
    layout = _layout(tmp_path)

    reset_session(layout, "never-seen")

    assert not sessions_root(layout).exists()


def test_touch_session_does_not_create_a_missing_dir(tmp_path):
    layout = _layout(tmp_path)

    touch_session(layout, "s", now=NOW)

    assert not sessions_root(layout).exists()


def test_touch_session_updates_the_directory_mtime(tmp_path):
    layout = _layout(tmp_path)
    directory = _make_session(layout, "s", age_days=3)

    touch_session(layout, "s", now=NOW)

    assert directory.stat().st_mtime == NOW.timestamp()


def test_prune_keeps_recently_touched_sessions(tmp_path):
    layout = _layout(tmp_path)
    directory = _make_session(layout, "s", age_days=8)  # created 8 days ago ...
    touch_session(layout, "s", now=NOW - timedelta(days=1))  # ... but touched yesterday

    assert prune_sessions(layout, now=NOW) == 0

    assert directory.is_dir()


def test_prune_removes_only_expired_session_dirs(tmp_path):
    layout = _layout(tmp_path)
    old = _make_session(layout, "old", age_days=8)
    fresh = _make_session(layout, "fresh", age_days=6)
    # The directory itself is old but a marker was created in hints/ recently: still active.
    busy = _make_session(layout, "busy", age_days=9)
    _set_mtime(busy / "hints", NOW - timedelta(days=1))
    stranger = sessions_root(layout) / "not-a-session"
    stranger.mkdir()
    _set_mtime(stranger, NOW - timedelta(days=30))

    assert prune_sessions(layout, now=NOW) == 1

    assert not old.exists() and fresh.is_dir() and busy.is_dir() and stranger.is_dir()
    assert sorted(p.name for p in sessions_root(layout).iterdir() if p.name.startswith(".trash-")) == []


def test_prune_uses_the_ttl_argument_and_default(tmp_path):
    layout = _layout(tmp_path)
    directory = _make_session(layout, "s", age_days=2)

    assert SESSION_DIR_TTL_SECONDS == 7 * DAY
    assert prune_sessions(layout, now=NOW) == 0
    assert prune_sessions(layout, now=NOW, ttl_seconds=DAY) == 1
    assert not directory.exists()


def test_prune_removes_leftover_trash(tmp_path):
    layout = _layout(tmp_path)
    trash = sessions_root(layout) / ".trash-0123456789abcdef"
    (trash / "hints").mkdir(parents=True)
    (trash / "hints" / "k.seen").touch()

    assert prune_sessions(layout, now=NOW) == 1

    assert not trash.exists()


def test_prune_without_a_sessions_directory_is_a_no_op(tmp_path):
    assert prune_sessions(_layout(tmp_path), now=NOW) == 0


def test_sessions_module_does_not_load_the_coordinator_or_sync_core():
    probe = (
        "import sys, agent_context.hooks.sessions;"
        "bad=('agent_context.runtime.coordinator','agent_context.store.sync','agent_context.store.writer',"
        "'agent_context.pipeline','agent_context.adapters','agent_context.inventory');"
        "print([m for m in sys.modules if any(m==b or m.startswith(b+'.') for b in bad)])"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe], env={**os.environ, "PYTHONPATH": SRC}, capture_output=True, text=True, check=True,
    )
    assert out.stdout.strip() == "[]"
    assert sessions.Claim  # the import above is the module under test
