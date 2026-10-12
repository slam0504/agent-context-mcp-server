"""doctor's wake token and worker log sections (spec 6.4, C24): a worker token means somebody
is responsible, a cooldown token means nobody is, and the log lines come from the capped
worker.log with a bounded read."""
import errno
import json
import os
import stat
import subprocess
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.doctor import (
    COOLDOWN_ADVICE, LOG_EVENT_LIMIT, LOG_TAIL_BYTES, WORKER_LOG_NOT_REGULAR, collect, exit_code, render_json,
    render_text, to_dict,
)
from agent_context.runtime.pending import pending_summary
from agent_context.runtime.statefiles import format_utc
from agent_context.runtime.status import StatusFile, TrackState, write_status
from agent_context.runtime.wake import read_token, try_launch
from agent_context.runtime.worker import spawn_detached, worker_main
from agent_context.runtime.worklog import LOG_NAME


def _write_token(project, clock, *, age, cooldown=None, token_id="t-1"):
    payload = {"token_id": token_id, "owner_pid": 1234, "created_at": format_utc(clock.now() - timedelta(seconds=age))}
    if cooldown is not None:
        payload["cooldown"] = cooldown
    project.state_dir.mkdir(parents=True, exist_ok=True)
    (project.state_dir / "wake.token").write_text(json.dumps(payload), encoding="utf-8")


def _wake(project, clock):
    return collect(project.load(), clock=clock).wake


# --- the two kinds of token ----------------------------------------------------------------------------

def test_no_token_means_no_worker_is_on_its_way(project, clock):
    wake = _wake(project, clock)

    assert wake.state == "none" and wake.created_at is None and wake.remaining_seconds is None
    assert "wake token: none" in render_text(collect(project.load(), clock=clock))


def test_a_live_worker_token_says_a_worker_is_responsible_and_shows_age_and_remaining_time(project, clock):
    _write_token(project, clock, age=10)

    report = collect(project.load(), clock=clock)

    assert (report.wake.state, report.wake.age_seconds, report.wake.remaining_seconds) == ("worker", 10.0, 50.0)
    assert report.wake.owner_pid == 1234 and report.wake.stale_seconds == 60
    text = render_text(report)
    assert "a worker is responsible for the pending work" in text
    assert "age=10s" in text and "remaining 50s of 60s" in text
    assert "NO worker" not in text
    assert not any("cooldown" in suggestion for suggestion in report.suggestions)


def test_a_live_cooldown_says_no_worker_is_handling_the_work_and_what_to_check(project, clock):
    _write_token(project, clock, age=10, cooldown=True)

    report = collect(project.load(), clock=clock)

    assert (report.wake.state, report.wake.age_seconds, report.wake.remaining_seconds) == ("cooldown", 10.0, 50.0)
    text = render_text(report)
    assert "NO worker is handling the work" in text
    assert "age=10s" in text and "remaining 50s of 60s" in text
    assert "a worker is responsible" not in text
    advice = COOLDOWN_ADVICE.format(state_dir=project.state_dir)
    assert advice in report.suggestions
    for needle in ("No worker is handling the pending work", "permissions", "filesystem", "I/O", "retry after the cooldown expires"):
        assert needle in advice
    assert str(project.state_dir) in advice


@pytest.mark.parametrize("cooldown", [None, False])
def test_a_token_without_the_cooldown_flag_or_with_it_false_is_a_worker_token(project, clock, cooldown):
    _write_token(project, clock, age=1, cooldown=cooldown)

    assert _wake(project, clock).state == "worker"


@pytest.mark.parametrize("cooldown", [False, True])
@pytest.mark.parametrize(
    ("age", "live", "remaining"),
    [(0, True, 60.0), (59, True, 1.0), (60, True, 0.0), (60.001, False, 0.0), (61, False, 0.0), (3600, False, 0.0)],
)
def test_the_expiry_boundary_is_the_launchers(project, clock, spawner, cooldown, age, live, remaining):
    _write_token(project, clock, age=age, cooldown=cooldown)

    wake = _wake(project, clock)
    launched = try_launch(project.layout, project.load().local.wake, spawner, clock=clock)

    kind = "cooldown" if cooldown else "worker"
    assert wake.state == (kind if live else f"{kind}_expired")
    assert wake.remaining_seconds == remaining
    # What the launcher does with the same token is the definition of "live".
    assert launched == (("cooldown" if cooldown else "already_pending") if live else "spawned")


def test_an_expired_token_says_the_next_trigger_replaces_it(project, clock):
    _write_token(project, clock, age=75, cooldown=True)

    report = collect(project.load(), clock=clock)

    text = render_text(report)
    assert "expired cooldown" in text and "the next trigger replaces it and starts a worker" in text
    assert "NO worker" not in text
    assert COOLDOWN_ADVICE.format(state_dir=project.state_dir) not in report.suggestions


def test_a_token_stamped_in_the_future_is_live_by_distance_like_the_launcher_judges_it(project, clock):
    _write_token(project, clock, age=-30)

    wake = _wake(project, clock)

    assert wake.state == "worker" and wake.age_seconds == -30.0 and wake.remaining_seconds == 30.0


def test_a_token_stamped_far_in_the_future_is_expired(project, clock):
    _write_token(project, clock, age=-61)

    assert _wake(project, clock).state == "worker_expired"


@pytest.mark.parametrize(
    "content",
    [
        "{broken",
        json.dumps({"token_id": "t", "owner_pid": 1}),
        json.dumps({"token_id": "t", "owner_pid": 1, "created_at": "2026-10-08T00:00:00"}),
        json.dumps({"token_id": "t", "owner_pid": 1, "created_at": "2026-10-08T00:00:00+00:00", "cooldown": "yes"}),
    ],
)
def test_a_token_a_launcher_would_replace_is_unusable(project, clock, content):
    project.state_dir.mkdir(parents=True)
    (project.state_dir / "wake.token").write_text(content, encoding="utf-8")

    report = collect(project.load(), clock=clock)

    assert report.wake.state == "unusable" and report.wake.created_at is None
    assert "the next launcher replaces it" in render_text(report)


def test_a_token_that_is_not_a_file_is_unusable_not_an_error(project, clock):
    (project.state_dir / "wake.token").mkdir(parents=True)

    assert _wake(project, clock).state == "unusable"


def test_a_token_that_cannot_even_be_examined_is_unusable_not_absent(project, clock, monkeypatch):
    project.state_dir.mkdir(parents=True)
    real = os.stat

    def stat(path, *args, **kwargs):
        if Path(path).name == "wake.token":
            raise PermissionError(errno.EACCES, "Permission denied")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)

    assert _wake(project, clock).state == "unusable"


# --- worker.log ------------------------------------------------------------------------------------------

def _write_log(project, text, *, raw=None):
    project.layout.logs_dir.mkdir(parents=True, exist_ok=True)
    (project.layout.logs_dir / LOG_NAME).write_bytes(raw if raw is not None else text.encode("utf-8"))


def _events(project, clock):
    return [(event.category, event.line) for event in collect(project.load(), clock=clock).log_events]


def test_a_missing_log_is_no_events_and_creates_no_directory(project, clock):
    assert _events(project, clock) == []
    assert not project.layout.logs_dir.exists()


def test_a_log_that_cannot_be_opened_as_a_file_is_no_events(project, clock):
    (project.layout.logs_dir / LOG_NAME).mkdir(parents=True)

    assert _events(project, clock) == []


def test_only_spawn_cooldown_and_repair_lines_are_reported_in_order(project, clock):
    _write_log(
        project,
        "t pid=1 worker started token=a sid=2\n"
        "t pid=1 worker start took 6.0s, over wake.spawn_timeout_seconds=5\n"
        "t pid=1 heartbeat write failed: OSError()\n"
        "t pid=2 status.json is corrupt, attempting to rebuild it from the initial state: x\n"
        "t pid=2 wake cooldown of 60s installed\n"
        "t pid=3 spawning the worker for token b failed: OSError()\n"
        "t pid=3 status.json was rebuilt from the initial state; its previous backoff information could not be kept\n"
        "t pid=3 cannot write the repaired status, nothing was run: OSError()\n",
    )

    assert [category for category, _ in _events(project, clock)] == [
        "spawn", "repair", "cooldown", "spawn", "repair", "repair",
    ]


def test_the_newest_lines_win_when_there_are_more_than_the_limit(project, clock):
    _write_log(project, "".join(f"t pid=1 wake cooldown of 60s installed #{n}\n" for n in range(LOG_EVENT_LIMIT + 5)))

    events = _events(project, clock)

    assert len(events) == LOG_EVENT_LIMIT
    assert events[0][1].endswith("#5") and events[-1][1].endswith(f"#{LOG_EVENT_LIMIT + 4}")


def test_the_limit_counts_events_not_lines(project, clock):
    events = "".join(f"t pid=1 wake cooldown of 60s installed #{n}\n" for n in range(3))
    other = "".join(f"t pid=1 worker started token=a sid={n}\n" for n in range(LOG_EVENT_LIMIT + 5))
    _write_log(project, events + other)

    assert [line[-2:] for _, line in _events(project, clock)] == ["#0", "#1", "#2"]


def test_only_the_tail_of_a_large_log_is_read_and_a_cut_first_line_is_dropped(project, clock):
    filler = "x" * 200 + "\n"
    head = "t pid=1 wake cooldown of 60s installed #old\n"
    tail = "t pid=1 wake cooldown of 60s installed #new\n"
    _write_log(project, head + filler * (LOG_TAIL_BYTES // len(filler) + 50) + tail)

    assert _events(project, clock) == [("cooldown", tail.rstrip("\n"))]


def test_a_first_line_cut_by_the_tail_window_is_dropped_even_when_its_rest_looks_like_an_event(project, clock):
    phrase = " wake cooldown of 60s installed\n"
    first = "p" * 500 + phrase
    second = "q" * (LOG_TAIL_BYTES - 99) + "\n"
    _write_log(project, first + second)
    window_start = len(first) + len(second) - LOG_TAIL_BYTES
    assert 0 < window_start < 500, "the window must begin inside the first line, before the phrase"

    assert _events(project, clock) == []


@pytest.mark.parametrize(
    ("offset", "kept"), [(-1, True), (0, True), (1, False)],
    ids=["window_starts_on_the_newline", "window_starts_exactly_at_a_line_start", "window_starts_one_byte_into_the_line"],
)
def test_the_first_line_of_the_window_is_dropped_only_when_the_window_starts_inside_it(project, clock, offset, kept):
    event = "t pid=1 wake cooldown of 60s installed #edge\n"
    before = "x" * 50 + "\n"
    filler = "y" * (LOG_TAIL_BYTES + offset - len(event) - 1) + "\n"
    _write_log(project, before + event + filler)
    size = (project.layout.logs_dir / LOG_NAME).stat().st_size
    assert size - LOG_TAIL_BYTES == len(before) + offset

    assert _events(project, clock) == ([("cooldown", event.rstrip("\n"))] if kept else [])


def test_a_long_line_is_shortened_and_bytes_that_are_not_text_do_not_matter(project, clock):
    _write_log(
        project, "", raw=b"\xff\xfe t pid=1 wake cooldown " + b"c" * 1000 + b"\n\x00\x01 repaired status \xc3\n",
    )

    events = _events(project, clock)

    assert [category for category, _ in events] == ["cooldown", "repair"]
    assert len(events[0][1]) == 300


def test_bytes_that_are_not_utf8_become_the_replacement_character_and_are_not_dropped(project, clock):
    _write_log(project, "", raw=b"t pid=1 wake cooldown \xff\xfe of 60s installed\n")

    assert _events(project, clock) == [("cooldown", "t pid=1 wake cooldown \ufffd\ufffd of 60s installed")]


def test_the_rotated_backup_is_not_read(project, clock):
    _write_log(project, "")
    (project.layout.logs_dir / "worker.log.1").write_text("t pid=1 wake cooldown of 60s installed\n", encoding="utf-8")

    assert _events(project, clock) == []


# --- the lines the real code writes (so a reworded log line breaks a test here) ---------------------------

def _worker(project, token_id, spawner, clock):
    return worker_main(project.config_dir, project.local_config, token_id, project.state_dir, clock=clock, spawner=spawner)


def _launch(project, spawner, clock):
    project.layout.ensure_dirs()
    assert try_launch(project.layout, project.load().local.wake, spawner, clock=clock) == "spawned"
    return spawner.calls[-1]


def test_a_slow_worker_start_is_reported_as_a_spawn_line(project, clock, spawner):
    token_id = _launch(project, spawner, clock)
    clock.advance(6)

    _worker(project, token_id, spawner, clock)

    events = _events(project, clock)
    assert [category for category, _ in events if category == "spawn"] == ["spawn"]
    assert any("over wake.spawn_timeout_seconds=5" in line for _, line in events)


def test_a_repair_is_reported_as_repair_lines(project, clock, spawner):
    project.layout.ensure_dirs()
    project.layout.status.write_text("{broken", encoding="utf-8")

    run_writer(project.load(), RunRequest("worker"), spawner=spawner, clock=clock)

    events = _events(project, clock)
    assert [category for category, _ in events] == ["repair", "repair"]
    assert "attempting to rebuild" in events[0][1] and "was rebuilt" in events[1][1]


def test_a_cooldown_is_reported_as_cooldown_lines_and_as_a_live_cooldown_token(project, clock, spawner, monkeypatch):
    class BrokenLock:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            raise OSError(errno.EIO, "I/O error")

        def __exit__(self, *exc_info):
            return None

    monkeypatch.setattr(coordinator, "WriterLock", BrokenLock)
    token_id = _launch(project, spawner, clock)

    _worker(project, token_id, spawner, clock)

    report = collect(project.load(), clock=clock)
    assert [event.category for event in report.log_events] == ["cooldown", "cooldown"]
    assert "attempting a wake cooldown" in report.log_events[0].line and "installed" in report.log_events[1].line
    assert report.wake.state == "cooldown" and report.wake.remaining_seconds == 60.0
    assert COOLDOWN_ADVICE.format(state_dir=project.state_dir) in report.suggestions


# --- a worker.log the launcher cannot append to (open_capped_log refuses it, so no worker starts) ----------

PROBLEM = "worker.log is not a regular file; automatic detached workers cannot start"

NOT_REGULAR = ["directory", "fifo", "symlink_to_devnull", "symlink_to_fifo", "symlink_to_directory"]
APPENDABLE = ["no_logs_dir", "no_log_file", "empty_file", "file_with_events", "symlink_to_file", "dangling_symlink"]


def _put_log(project, tmp_path, kind):
    """Builds logs/worker.log as `kind` and returns its path."""
    logs = project.layout.logs_dir
    path = logs / LOG_NAME
    if kind == "no_logs_dir":
        return path
    logs.mkdir(parents=True, exist_ok=True)
    if kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        os.mkfifo(path)
    elif kind == "symlink_to_devnull":
        path.symlink_to(os.devnull)
    elif kind == "symlink_to_fifo":
        os.mkfifo(tmp_path / "elsewhere.fifo")
        path.symlink_to(tmp_path / "elsewhere.fifo")
    elif kind == "symlink_to_directory":
        (tmp_path / "elsewhere").mkdir()
        path.symlink_to(tmp_path / "elsewhere")
    elif kind == "empty_file":
        path.write_bytes(b"")
    elif kind == "file_with_events":
        path.write_text("t pid=1 wake cooldown of 60s installed\n", encoding="utf-8")
    elif kind == "symlink_to_file":
        (tmp_path / "elsewhere.log").write_bytes(b"")
        path.symlink_to(tmp_path / "elsewhere.log")
    elif kind == "dangling_symlink":
        path.symlink_to(tmp_path / "nowhere.log")
    else:
        assert kind == "no_log_file", kind
    return path


@pytest.mark.parametrize("kind", NOT_REGULAR)
def test_a_worker_log_that_is_not_a_regular_file_is_reported_in_json_and_in_text(project, clock, tmp_path, kind):
    _put_log(project, tmp_path, kind)

    report = collect(project.load(), clock=clock)

    data = json.loads(render_json(report))
    assert data["worker_log_error"] == PROBLEM
    assert data["log_events"] == []
    assert PROBLEM in render_text(report).splitlines()


@pytest.mark.parametrize("kind", APPENDABLE)
def test_a_worker_log_the_launcher_can_append_to_is_not_a_problem(project, clock, tmp_path, kind):
    _put_log(project, tmp_path, kind)

    report = collect(project.load(), clock=clock)

    assert json.loads(render_json(report))["worker_log_error"] is None
    assert "not a regular file" not in render_text(report)


@pytest.mark.skipif(os.geteuid() == 0, reason="file permissions do not bind root")
def test_a_regular_worker_log_that_doctor_cannot_read_is_not_a_problem(project, clock):
    # The launcher only appends, and the mode 0o200 allows that; the log merely has no events to show.
    project.layout.logs_dir.mkdir(parents=True)
    path = project.layout.logs_dir / LOG_NAME
    path.write_text("t pid=1 wake cooldown of 60s installed\n", encoding="utf-8")
    path.chmod(0o200)
    try:
        report = collect(project.load(), clock=clock)
    finally:
        path.chmod(0o600)

    assert report.worker_log_error is None and report.log_events == ()


@pytest.mark.parametrize("code", [errno.EACCES, errno.ELOOP, errno.EIO])
def test_a_worker_log_that_cannot_be_examined_is_not_claimed_to_be_a_non_regular_file(project, clock, code, monkeypatch):
    (project.layout.logs_dir / LOG_NAME).mkdir(parents=True)
    real = os.stat

    def stat_(path, *args, **kwargs):
        if Path(path).name == LOG_NAME:
            raise OSError(code, os.strerror(code))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat_)

    report = collect(project.load(), clock=clock)

    assert report.worker_log_error is None and report.log_events == ()


def test_the_log_problem_changes_neither_the_observed_state_nor_the_exit_code(project, clock, tmp_path, put_marker, make_db):
    make_db(project.db_path, last_clean_generation=1)
    project.layout.ensure_dirs()
    project.write_doc("a.md")
    put_marker(project.layout, project.canonical("a.md"))
    before = collect(project.load(), clock=clock)
    _put_log(project, tmp_path, "symlink_to_devnull")

    after = collect(project.load(), clock=clock)

    assert (after.state, after.reason, exit_code(after)) == ("requested", "dirty_markers", 0)
    assert before.worker_log_error is None and after.worker_log_error == PROBLEM
    # Only the advice changes with it (it no longer promises a worker the report says cannot come).
    assert {**to_dict(after), "worker_log_error": None, "suggestions": None} == {**to_dict(before), "suggestions": None}
    assert before.suggestions != after.suggestions


# --- the real launcher and the real spawner agree with the report ------------------------------------------

@pytest.fixture
def popen_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kwargs: calls.append(argv))
    return calls


def _launch_for_real(project, clock, put_marker, make_db):
    """Pending work, then try_launch with the real spawn_detached (only Popen is replaced, to
    see whether it is reached). Returns the outcome and the lines the launcher logged."""
    make_db(project.db_path, last_clean_generation=1)
    project.layout.ensure_dirs()
    project.write_doc("a.md")
    put_marker(project.layout, project.canonical("a.md"))
    lines = []
    spawner = spawn_detached(("--config-dir", str(project.config_dir), "--local-config", str(project.local_config)), project.layout)
    outcome = try_launch(project.layout, project.load().local.wake, spawner, clock=clock, log=lines.append)
    return outcome, lines


@pytest.mark.parametrize("kind", NOT_REGULAR)
def test_a_launch_with_a_non_regular_worker_log_fails_to_spawn_and_doctor_says_why(
    project, clock, tmp_path, put_marker, make_db, popen_calls, kind,
):
    path = _put_log(project, tmp_path, kind)
    before = (path.is_symlink(), os.readlink(path) if path.is_symlink() else None, stat.S_IFMT(path.lstat().st_mode))

    outcome, lines = _launch_for_real(project, clock, put_marker, make_db)

    assert outcome == "spawn_failed" and popen_calls == []
    assert len(lines) == 1 and "spawning the worker" in lines[0]
    assert read_token(project.layout) is None and not project.layout.wake_token.exists()
    assert (pending_summary(project.layout).incremental_work, len(list(project.layout.dirty_dir.iterdir()))) == (1, 1)
    assert (path.is_symlink(), os.readlink(path) if path.is_symlink() else None, stat.S_IFMT(path.lstat().st_mode)) == before
    report = collect(project.load(), clock=clock)
    assert report.worker_log_error == PROBLEM
    assert (report.state, report.reason, report.wake.state) == ("requested", "dirty_markers", "none")


@pytest.mark.parametrize("kind", APPENDABLE)
def test_a_launch_with_an_appendable_worker_log_spawns_and_doctor_reports_no_problem(
    project, clock, tmp_path, put_marker, make_db, popen_calls, kind,
):
    _put_log(project, tmp_path, kind)

    outcome, lines = _launch_for_real(project, clock, put_marker, make_db)

    assert outcome == "spawned" and len(popen_calls) == 1 and lines == []
    assert (project.layout.logs_dir / LOG_NAME).exists()
    report = collect(project.load(), clock=clock)
    assert report.worker_log_error is None and report.wake.state == "worker"


# --- a wake.token the launcher cannot install over (os.replace onto a directory fails) --------------------

TOKEN_PROBLEM = "wake.token is a directory; launchers cannot install a token, so automatic detached workers cannot start"


def _put_token_path(project, tmp_path, kind):
    project.state_dir.mkdir(parents=True, exist_ok=True)
    path = project.layout.wake_token
    if kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        os.mkfifo(path)
    else:
        assert kind == "symlink_to_directory", kind
        (tmp_path / "elsewhere").mkdir()
        path.symlink_to(tmp_path / "elsewhere")


def test_a_wake_token_that_is_a_directory_stops_every_launch_and_doctor_says_so(
    project, clock, tmp_path, put_marker, make_db, popen_calls,
):
    _put_token_path(project, tmp_path, "directory")

    with pytest.raises(IsADirectoryError):
        _launch_for_real(project, clock, put_marker, make_db)

    assert popen_calls == [] and project.layout.wake_token.is_dir() and not project.layout.wake_token.is_symlink()
    assert pending_summary(project.layout).incremental_work == 1
    report = collect(project.load(), clock=clock)
    assert report.wake_token_error == TOKEN_PROBLEM
    assert json.loads(render_json(report))["wake_token_error"] == TOKEN_PROBLEM
    assert TOKEN_PROBLEM in render_text(report).splitlines()
    # The wake state, the observed state and the exit code are what they were before the field existed.
    assert (report.wake.state, report.state, report.reason, exit_code(report)) == ("unusable", "requested", "dirty_markers", 0)
    assert report.worker_log_error is None


@pytest.mark.parametrize("kind", ["fifo", "symlink_to_directory"])
def test_a_wake_token_the_launcher_replaces_is_not_a_problem_and_the_launch_spawns(
    project, clock, tmp_path, put_marker, make_db, popen_calls, kind,
):
    _put_token_path(project, tmp_path, kind)
    before = collect(project.load(), clock=clock)
    assert before.wake.state == "unusable" and before.wake_token_error is None

    outcome, lines = _launch_for_real(project, clock, put_marker, make_db)

    assert outcome == "spawned" and len(popen_calls) == 1 and lines == []
    assert not project.layout.wake_token.is_symlink() and project.layout.wake_token.is_file()
    assert (tmp_path / "elsewhere").is_dir() or kind == "fifo"
    after = collect(project.load(), clock=clock)
    assert after.wake.state == "worker" and after.wake_token_error is None
    assert json.loads(render_json(after))["wake_token_error"] is None
    assert "launchers cannot install a token" not in render_text(after)


@pytest.mark.parametrize("code", [errno.EACCES, errno.ELOOP, errno.EIO])
def test_a_wake_token_that_cannot_be_examined_is_not_claimed_to_be_a_directory(project, clock, code, monkeypatch):
    project.state_dir.mkdir(parents=True)
    real = os.lstat

    def lstat(path, *args, **kwargs):
        if Path(path).name == "wake.token":
            raise OSError(code, os.strerror(code))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)

    assert collect(project.load(), clock=clock).wake_token_error is None


UNUSABLE_LINE = "wake token: present but unusable (unreadable, incomplete or no UTC offset); the next launcher replaces it"


@pytest.mark.parametrize(("kind", "line"), [
    ("directory", "wake token: present but unusable (see below)"),
    ("fifo", UNUSABLE_LINE),
    ("symlink_to_directory", UNUSABLE_LINE),
    ("garbage_file", UNUSABLE_LINE),
])
def test_the_wake_line_claims_a_replacement_only_when_the_launcher_can_replace_the_token(
    project, clock, tmp_path, make_db, kind, line,
):
    make_db(project.db_path, last_clean_generation=1)
    if kind == "garbage_file":
        project.layout.wake_token.write_text("{broken", encoding="utf-8")
    else:
        _put_token_path(project, tmp_path, kind)

    report = collect(project.load(), clock=clock)

    text = render_text(report).splitlines()
    assert report.wake.state == "unusable"
    assert line in text
    assert (TOKEN_PROBLEM in text) == (kind == "directory")
    assert (json.loads(render_json(report))["wake"]["state"], exit_code(report)) == ("unusable", 0)
    if kind == "directory":
        assert not any("replaces it" in entry for entry in text)


# --- the advice never promises a worker the report says cannot come (codex msg 1293, I2) -------------------

REQUESTED_ADVICE = {
    "normal": "Pending work is waiting. The next hook wakes a worker for it; run `agent-context reconcile` to process it now.",
    "cooldown": (
        "Pending work is waiting. After the wake cooldown expires, the next hook can wake a worker for it; "
        "run `agent-context reconcile` to process it now."
    ),
    "blocked": "Automatic detached workers cannot start because of the problem reported above; "
    "run `agent-context reconcile` to process it now.",
}
CORRUPT_ADVICE = {
    "normal": (
        "status.json cannot be parsed. A writer repairs it: the next hook wakes a repair worker automatically, "
        "and `agent-context reconcile` repairs it now. The backoff information it held cannot be recovered."
    ),
    "cooldown": (
        "status.json cannot be parsed. A writer repairs it: after the wake cooldown expires, the next hook can wake "
        "a repair worker, and `agent-context reconcile` repairs it now. The backoff information it held cannot be recovered."
    ),
    "blocked": (
        "status.json cannot be parsed. Automatic detached workers cannot start because of the problem reported above; "
        "run `agent-context reconcile` to repair it now. The backoff information it held cannot be recovered."
    ),
}


def _no_worker_problem(project, clock, tmp_path, problem):
    """A wake.token that is a directory cannot also be a cooldown token, so that problem has no combined case."""
    if problem == "expired_cooldown":
        _write_token(project, clock, age=75, cooldown=True)
    if problem in ("cooldown", "cooldown_and_worker_log_error"):
        _write_token(project, clock, age=10, cooldown=True)
    if problem in ("worker_log_error", "cooldown_and_worker_log_error"):
        _put_log(project, tmp_path, "directory")
    if problem == "wake_token_error":
        _put_token_path(project, tmp_path, "directory")


CASES = [
    ("none", "normal"), ("expired_cooldown", "normal"), ("cooldown", "cooldown"),
    ("worker_log_error", "blocked"), ("wake_token_error", "blocked"),
    ("cooldown_and_worker_log_error", "blocked"),
]


@pytest.mark.parametrize(("problem", "kind"), CASES)
def test_the_requested_advice_follows_whether_a_worker_can_come(
    project, clock, tmp_path, put_marker, make_db, problem, kind,
):
    make_db(project.db_path, last_clean_generation=1)
    project.layout.ensure_dirs()
    project.write_doc("a.md")
    put_marker(project.layout, project.canonical("a.md"))
    _no_worker_problem(project, clock, tmp_path, problem)

    report = collect(project.load(), clock=clock)

    assert (report.state, report.reason, exit_code(report)) == ("requested", "dirty_markers", 0)
    assert report.suggestions[0] == REQUESTED_ADVICE[kind]
    assert (COOLDOWN_ADVICE.format(state_dir=project.state_dir) in report.suggestions) == (problem.startswith("cooldown"))
    if kind != "normal":
        assert not any("wakes a worker" in advice for advice in report.suggestions)
    assert json.loads(render_json(report))["suggestions"][0] == REQUESTED_ADVICE[kind]


@pytest.mark.parametrize(("problem", "kind"), CASES)
def test_the_status_corrupt_advice_follows_whether_a_worker_can_come(project, clock, tmp_path, make_db, problem, kind):
    make_db(project.db_path, last_clean_generation=1)
    project.layout.ensure_dirs()
    project.layout.status.write_text("{broken", encoding="utf-8")
    _no_worker_problem(project, clock, tmp_path, problem)

    report = collect(project.load(), clock=clock)

    assert (report.state, report.reason, report.status.file, exit_code(report)) == ("failed", "status_corrupt", "corrupt", 1)
    assert report.suggestions[0] == CORRUPT_ADVICE[kind]
    assert (COOLDOWN_ADVICE.format(state_dir=project.state_dir) in report.suggestions) == (problem.startswith("cooldown"))
    if kind != "normal":
        assert not any("wakes a repair worker" in advice or "wakes a worker" in advice for advice in report.suggestions)


def test_an_automatic_start_error_outranks_a_live_cooldown(
    project, clock, tmp_path, put_marker, make_db,
):
    make_db(project.db_path, last_clean_generation=1)
    project.layout.ensure_dirs()
    project.write_doc("a.md")
    put_marker(project.layout, project.canonical("a.md"))
    _write_token(project, clock, age=10, cooldown=True)
    _put_log(project, tmp_path, "directory")

    report = collect(project.load(), clock=clock)

    assert report.wake.state == "cooldown" and report.worker_log_error == PROBLEM
    assert report.suggestions[0] == REQUESTED_ADVICE["blocked"] and "cooldown expires" not in report.suggestions[0]


# --- the failed-track advice does not promise an automatic retry either (controller ruling after the re-review) ---

FAILED_TRACK_USUAL = (
    "Review the failed track and discovery details above, fix the problem, then run `agent-context reconcile "
    "--ignore-backoff` to retry now; otherwise the retry waits for next_retry_after and the next hook."
)
FAILED_TRACK_CANNOT_START = (
    "Review the failed track and discovery details above, fix the problem, then run `agent-context reconcile "
    "--ignore-backoff` to retry now; automatic detached workers cannot start because of the problem reported above, "
    "so no automatic retry will run."
)


@pytest.mark.parametrize("track", ["full_sync", "incremental"])
@pytest.mark.parametrize(
    ("problem", "cannot_start"),
    [
        ("none", False), ("expired_cooldown", False), ("cooldown", False),
        ("worker_log_error", True), ("wake_token_error", True), ("cooldown_and_worker_log_error", True),
    ],
)
def test_the_failed_track_advice_drops_the_automatic_retry_when_no_worker_can_start(
    project, clock, tmp_path, make_db, track, problem, cannot_start,
):
    make_db(project.db_path, last_clean_generation=1)
    project.layout.ensure_dirs()
    failed = TrackState("partial", 1, clock.now() + timedelta(seconds=30), None, None, ())
    write_status(project.layout, replace(StatusFile.initial(), **{track: failed}))
    _no_worker_problem(project, clock, tmp_path, problem)

    report = collect(project.load(), clock=clock)

    assert (report.state, report.reason, exit_code(report)) == ("failed", f"{track}_failed", 1)
    assert report.suggestions[0] == (FAILED_TRACK_CANNOT_START if cannot_start else FAILED_TRACK_USUAL)
