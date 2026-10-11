"""A FIFO (or a symlink to one) at a state-file path must not make a reader, a launcher, a
worker or the coordinator wait forever: opening a FIFO for reading or writing blocks until
somebody opens the other end. The guarantee holds while the path's type is stable; a path that
is swapped for a FIFO between a check and the open that follows it is not covered (the checks
that run before an open by path, such as the index path's, leave that window). Every scenario
runs in a child process with a timeout, so a regression fails this test instead of hanging the
suite."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

TIMEOUT_SECONDS = 10

PRELUDE = """
import os, stat, sys
from datetime import datetime, timezone
from pathlib import Path

from agent_context.config.loader import load_config
from agent_context.runtime.statefiles import StateLayout


class Clock:
    def now(self):
        return datetime(2026, 10, 8, tzinfo=timezone.utc)


clock = Clock()
config = load_config(Path(sys.argv[1]), Path(sys.argv[2]))
layout = StateLayout.for_config(config)
"""

STATUS_UNREADABLE = """
from agent_context.runtime.status import StatusUnreadableError, read_status
try:
    read_status(layout)
except StatusUnreadableError:
    print("unreadable")
"""

# (id, path under the state dir, child code, expected stdout)
SCENARIOS = [
    ("read_token", "wake.token", "from agent_context.runtime.wake import read_token\nprint(read_token(layout))", "None"),
    (
        "try_launch", "wake.token",
        "from agent_context.runtime.wake import try_launch\n"
        "print(try_launch(layout, config.local.wake, lambda token_id: None, clock=clock))",
        "spawned",
    ),
    (
        "install_cooldown", "wake.token",
        "from agent_context.runtime.wake import install_cooldown\n"
        "print(install_cooldown(layout, config.local.wake, clock=clock))",
        "True",
    ),
    (
        "release_own_token", "wake.token",
        "from agent_context.runtime.wake import release_own_token\nrelease_own_token(layout, 'x')\nprint('released')",
        "released",
    ),
    (
        "wake_if_due", "wake.token",
        "from agent_context.runtime.pending import create_request\n"
        "from agent_context.runtime.trigger import wake_if_due\n"
        "create_request(layout, operation='reconcile', scope='all', sources=(), reasons=('x',), clock=clock)\n"
        "print(wake_if_due(config, layout, lambda token_id: None, clock=clock))",
        "spawned",
    ),
    ("read_status", "status.json", STATUS_UNREADABLE, "unreadable"),
    (
        "observe", "status.json",
        "from agent_context.runtime.observe import observe\nobservation = observe(config, layout, clock=clock)\n"
        "print(observation.state, observation.reason)",
        "failed status_corrupt",
    ),
    (
        "wake_if_due_without_work", "status.json",
        "from agent_context.runtime.trigger import wake_if_due\n"
        "print(wake_if_due(config, layout, lambda token_id: None, clock=clock))",
        "None",
    ),
    (
        "run_writer", "status.json",
        "from agent_context.runtime.coordinator import RunRequest, run_writer\n"
        "result = run_writer(config, RunRequest('worker'), spawner=lambda token_id: None, clock=clock)\n"
        "print(result.outcome, result.reason_code)",
        "failed state_io_failed",
    ),
    (
        "log_event", "logs/worker.log",
        "from agent_context.runtime.worklog import log_event\nlog_event(layout, clock, 'hello')\n"
        "print(stat.S_ISREG(os.stat(layout.logs_dir / 'worker.log').st_mode))",
        "False",
    ),
    (
        "open_capped_log", "logs/worker.log",
        "from agent_context.runtime.worklog import open_capped_log\n"
        "reader = os.open(layout.logs_dir / 'worker.log', os.O_RDONLY | os.O_NONBLOCK)\n"
        "try:\n    open_capped_log(layout)\nexcept OSError:\n    print('refused')",
        "refused",
    ),
    (
        "classify_db", "index.db",
        "from agent_context.runtime.observe import classify_db\nprint(classify_db(config.local.db_path))",
        "unrecognized",
    ),
    (
        "observe_db", "index.db",
        "from agent_context.runtime.observe import observe\nobservation = observe(config, layout, clock=clock)\n"
        "print(observation.state, observation.reason)",
        "unavailable schema_mismatch",
    ),
]


def _make_special(project, tmp_path, relative, kind):
    target = project.state_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if kind == "fifo":
        os.mkfifo(target)
    else:
        fifo = tmp_path / "elsewhere.fifo"
        os.mkfifo(fifo)
        target.symlink_to(fifo)


def _run_child(project, child_env, code):
    try:
        completed = subprocess.run(
            [sys.executable, "-c", PRELUDE + code, str(project.config_dir), str(project.local_config)],
            env=child_env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"blocked for more than {TIMEOUT_SECONDS}s on a special file")
    assert completed.returncode == 0, completed.stderr
    return completed.stdout.strip()


@pytest.mark.parametrize("kind", ["fifo", "symlink_to_fifo"])
@pytest.mark.parametrize(("name", "relative", "code", "expected"), SCENARIOS, ids=[item[0] for item in SCENARIOS])
def test_a_special_file_at_a_state_path_is_treated_as_unusable_and_never_waited_on(
    project, child_env, tmp_path, make_db, name, relative, code, expected, kind,
):
    project.layout.ensure_dirs()
    if relative != "index.db":
        make_db(project.db_path, last_clean_generation=1)
    _make_special(project, tmp_path, relative, kind)

    assert _run_child(project, child_env, code) == expected


# The unit tests import the helper inside the test, so the scenarios above run (and, before the fix, block)
# even where the helper does not exist yet.
def test_read_regular_file_returns_the_bytes_of_a_regular_file(tmp_path):
    from agent_context.runtime.statefiles import read_regular_file

    path = tmp_path / "state.json"
    path.write_bytes(b'{"a": 1}')

    assert read_regular_file(path) == b'{"a": 1}'


def test_read_regular_file_follows_a_symlink_to_a_regular_file(tmp_path):
    from agent_context.runtime.statefiles import read_regular_file

    (tmp_path / "real").write_bytes(b"data")
    (tmp_path / "link").symlink_to(tmp_path / "real")

    assert read_regular_file(tmp_path / "link") == b"data"


def test_read_regular_file_reports_a_missing_file_as_file_not_found(tmp_path):
    from agent_context.runtime.statefiles import read_regular_file

    with pytest.raises(FileNotFoundError):
        read_regular_file(tmp_path / "missing")


@pytest.mark.parametrize("target", ["a directory", "/dev/null"])
def test_read_regular_file_refuses_what_is_not_a_regular_file(tmp_path, target):
    from agent_context.runtime.statefiles import read_regular_file

    path = tmp_path if target == "a directory" else Path(target)

    with pytest.raises(OSError, match="not a regular file") as raised:
        read_regular_file(path)
    assert not isinstance(raised.value, FileNotFoundError)


def test_read_regular_file_refuses_a_fifo_without_waiting(tmp_path, child_env):
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    code = (
        "import sys\nfrom pathlib import Path\nfrom agent_context.runtime.statefiles import read_regular_file\n"
        "try:\n    read_regular_file(Path(sys.argv[1]))\nexcept OSError as exc:\n    print('refused', exc.errno)\n"
    )
    try:
        completed = subprocess.run(
            [sys.executable, "-c", code, str(fifo)], env=child_env, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, timeout=TIMEOUT_SECONDS, check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("read_regular_file blocked on a FIFO")
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.split()[0] == "refused"
