"""`agent-context hook <event>` end to end (Plan 4 Task 3). Most tests run the real CLI in a
subprocess. Markers and requests are checked with an unrecognized index file in place: a fatal
index never wakes a worker, so nothing consumes what the hook wrote and no real worker starts."""
import json
import os
import re
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from agent_context.hooks import entry
from agent_context.hooks.budget import WATCHDOG_TOLERANCE_MS
from agent_context.hooks.entry import run_hook
from agent_context.hooks.payload import MAX_PAYLOAD_BYTES
from agent_context.hooks.sessions import claim_hint, session_dir, sessions_root
from agent_context.runtime.pending import new_marker, write_marker
from agent_context.runtime.statefiles import SYSTEM_CLOCK
from agent_context.runtime.launch import wake_if_pending
from tests.runtime.conftest import T0, FakeClock, RecordingSpawner

FIXTURES = Path(__file__).parent / "fixtures" / "claude_code"


def session_id_of(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))["session_id"]


def payload(name, **fields):
    data = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    data.update(fields)
    return json.dumps(data).encode()


def fatal_index(project):
    project.db_path.parent.mkdir(parents=True, exist_ok=True)
    project.db_path.write_bytes(b"this is not a sqlite database" * 20)


def hook_args(project, event):
    return [event, "--config-dir", str(project.config_dir), "--local-config", str(project.local_config)]


def run_cli(args, stdin, child_env, timeout=60):
    return subprocess.run(
        [sys.executable, "-m", "agent_context.cli", "hook", *args], input=stdin, capture_output=True, env=child_env,
        timeout=timeout, check=False,
    )


def markers(project):
    directory = project.layout.dirty_dir
    return sorted(directory.iterdir()) if directory.exists() else []


def requests(project):
    directory = project.layout.requests_pending_dir
    return sorted(directory.iterdir()) if directory.exists() else []


def write_post_tool_use(project, path, *, name="post_tool_use_write.json", cwd=None):
    return payload(name, cwd=str(cwd or project.root), tool_input={"file_path": str(path)})


# --- PostToolUse / SessionStart / SessionEnd ---------------------------------------------

def test_post_tool_use_under_a_root_writes_a_marker_and_prints_nothing(project, child_env):
    fatal_index(project)
    target = project.write_doc("a.md")

    done = run_cli(hook_args(project, "post-tool-use"), write_post_tool_use(project, target), child_env)

    assert done.returncode == 0 and done.stdout == b""
    assert len(markers(project)) == 1


def test_post_tool_use_edit_and_a_relative_path_with_an_absolute_cwd(project, child_env):
    fatal_index(project)
    project.write_doc("rel.md")
    stdin = payload(
        "post_tool_use_edit.json", cwd=str(project.approved.parent), tool_input={"file_path": "approved/rel.md"},
    )

    done = run_cli(hook_args(project, "post-tool-use"), stdin, child_env)

    assert done.returncode == 0 and done.stdout == b"" and len(markers(project)) == 1


def test_post_tool_use_without_a_cwd_only_handles_absolute_paths(project, child_env):
    fatal_index(project)
    absolute = project.write_doc("abs.md")
    run_cli(
        hook_args(project, "post-tool-use"),
        json.dumps({**json.loads(write_post_tool_use(project, absolute)), "cwd": None}).encode(), child_env,
    )
    assert len(markers(project)) == 1

    # A relative path must not be resolved against this process's cwd (here: the approved root).
    relative = json.dumps({
        **json.loads(write_post_tool_use(project, "other.md")), "cwd": None,
    }).encode()
    process = subprocess.run(
        [sys.executable, "-m", "agent_context.cli", "hook", *hook_args(project, "post-tool-use")],
        input=relative, capture_output=True, env=child_env, cwd=project.approved, check=False,
    )

    assert process.returncode == 0 and len(markers(project)) == 1


def test_post_tool_use_outside_roots_writes_nothing(project, child_env, tmp_path):
    fatal_index(project)
    outside = tmp_path / "elsewhere" / "x.md"

    done = run_cli(hook_args(project, "post-tool-use"), write_post_tool_use(project, outside), child_env)

    assert done.returncode == 0 and done.stdout == b"" and markers(project) == []


def test_post_tool_use_matches_a_root_through_a_symlinked_path_spelling(project, child_env, tmp_path):
    canonical_root = project.approved.resolve()
    local = yaml.safe_load(project.local_config.read_text(encoding="utf-8"))
    local["roots"][0]["path"] = str(canonical_root)  # the configured root uses the canonical spelling
    project.local_config.write_text(yaml.safe_dump(local), encoding="utf-8")
    alias = tmp_path / "alias-of-approved"
    alias.symlink_to(canonical_root, target_is_directory=True)
    fatal_index(project)
    (canonical_root / "a.md").write_text("---\nname: a\n---\nBody.\n", encoding="utf-8")
    (canonical_root / "b.md").write_text("---\nname: b\n---\nBody.\n", encoding="utf-8")

    # An alias we made ourselves (path and cwd both use it) ...
    first = run_cli(hook_args(project, "post-tool-use"), write_post_tool_use(project, alias / "a.md", cwd=alias), child_env)
    assert first.returncode == 0 and len(markers(project)) == 1
    # ... and tmp_path's own spelling, which is itself an alias on macOS (/var -> /private/var).
    second = run_cli(
        hook_args(project, "post-tool-use"), write_post_tool_use(project, project.approved / "b.md"), child_env,
    )
    assert second.returncode == 0 and len(markers(project)) == 2


def test_session_start_startup_creates_a_request(project, child_env):
    fatal_index(project)

    done = run_cli(hook_args(project, "session-start"), payload("session_start_startup.json"), child_env)

    assert done.returncode == 0 and done.stdout == b"" and len(requests(project)) == 1


def test_session_start_compact_resets_the_session_and_creates_no_request(project, child_env):
    fatal_index(project)
    session_id = session_id_of("session_start_compact.json")
    claim_hint(project.layout, session_id, "k").keep()
    assert session_dir(project.layout, session_id).exists()

    done = run_cli(hook_args(project, "session-start"), payload("session_start_compact.json"), child_env)

    assert done.returncode == 0 and done.stdout == b""
    assert not session_dir(project.layout, session_id).exists() and requests(project) == []


def test_session_end_removes_the_session_dir(project, child_env):
    fatal_index(project)
    session_id = session_id_of("session_end_other.json")
    claim_hint(project.layout, session_id, "k").keep()

    done = run_cli(hook_args(project, "session-end"), payload("session_end_other.json"), child_env)

    assert done.returncode == 0 and done.stdout == b""
    assert not session_dir(project.layout, session_id).exists()


# --- UserPromptSubmit (Part A: wake only) ------------------------------------------------

def _run_in_process(argv, stdin_bytes, *, spawner, stderr=None, clock=SYSTEM_CLOCK):
    import io

    stdin_r, stdin_w = os.pipe()
    out_r, out_w = os.pipe()
    os.write(stdin_w, stdin_bytes)
    os.close(stdin_w)
    stderr = stderr if stderr is not None else io.StringIO()
    try:
        result = run_hook(
            argv, stdin_fd=stdin_r, stdout_fd=out_w, stderr=stderr, env={}, clock=clock, spawner=spawner,
            exit=lambda code: None,
        )
        os.close(out_w)
        return result, os.read(out_r, 65536), stderr
    finally:
        os.close(stdin_r)
        os.close(out_r)


def test_user_prompt_submit_in_part_a_prints_nothing_and_wakes_when_due(project, monkeypatch):
    monkeypatch.setattr(entry, "PROMPT_DEADLINE_MS", 10_000)  # a slow config load must not skip the wake
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    write_marker(project.layout, new_marker(project.canonical("a.md"), reason="test", tool=None, clock=SYSTEM_CLOCK))
    spawner = RecordingSpawner()

    result, stdout, _ = _run_in_process(
        hook_args(project, "user-prompt-submit"), payload("user_prompt_submit_plain.json"), spawner=spawner,
    )

    assert result == 0 and stdout == b""
    assert len(spawner.calls) == 1


def test_user_prompt_submit_with_unclosed_stdin_exits_within_the_deadline(project, child_env, tmp_path):
    # stdout and stderr go to files, so nothing here blocks on a pipe read: wait(timeout) bounds the
    # whole test, and a child that never ends is killed and reaped before the timeout is re-raised.
    out_path, err_path = tmp_path / "hook-stdout.bin", tmp_path / "hook-stderr.bin"
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        process = subprocess.Popen(
            [sys.executable, "-m", "agent_context.cli", "hook", *hook_args(project, "user-prompt-submit")],
            stdin=subprocess.PIPE, stdout=out, stderr=err, env=child_env,
        )
        try:
            # stdin stays open (communicate() would close it): only the deadline can end the process.
            process.wait(timeout=30)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)
            process.stdin.close()
    stdout, stderr = out_path.read_bytes(), err_path.read_bytes()
    elapsed = [float(value) for value in re.findall(r"elapsed_ms=([0-9.]+)", stderr.decode())]

    assert process.returncode == 0 and stdout == b""
    # The stdin timeout and the watchdog may both report (whichever wins the race ends the process).
    assert elapsed, stderr
    print(f"TIMING unclosed_stdin_exit_over_deadline {max(elapsed) - entry.PROMPT_DEADLINE_MS:.2f}")
    from agent_context.hooks.budget import WATCHDOG_TOLERANCE_MS

    assert min(elapsed) >= entry.PROMPT_DEADLINE_MS - 1
    assert max(elapsed) <= entry.PROMPT_DEADLINE_MS + WATCHDOG_TOLERANCE_MS


def test_post_tool_use_with_unclosed_stdin_exits_zero_on_the_stdin_budget(project, child_env, tmp_path):
    # No watchdog is armed outside user-prompt-submit: only read_bounded's own budget
    # (NON_PROMPT_STDIN_MS) can end this process. The other two events share this path up to the read.
    # stdout and stderr go to files, so nothing here blocks on a pipe read: wait(timeout) bounds the
    # whole test, and a child that never ends is killed and reaped before the timeout is re-raised.
    out_path, err_path = tmp_path / "hook-stdout.bin", tmp_path / "hook-stderr.bin"
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        process = subprocess.Popen(
            [sys.executable, "-m", "agent_context.cli", "hook", *hook_args(project, "post-tool-use")],
            stdin=subprocess.PIPE, stdout=out, stderr=err, env=child_env,
        )
        try:
            process.wait(timeout=30)  # stdin stays open the whole time
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)
            process.stdin.close()
    stdout, stderr = out_path.read_bytes(), err_path.read_bytes()

    assert process.returncode == 0 and stdout == b""
    assert b"StdinTimeout" in stderr and b"watchdog" not in stderr, stderr
    assert markers(project) == []


_STUCK_SPAWNER_CHILD = """
import os, sys, time
from agent_context.hooks.entry import run_hook

run_hook(sys.argv[1:], stdin_fd=0, stdout_fd=1, stderr=sys.stderr, env=os.environ, spawner=lambda token: time.sleep(60))
"""


def test_watchdog_exit_during_wake_leaves_a_recoverable_state(project, child_env):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    write_marker(project.layout, new_marker(project.canonical("a.md"), reason="test", tool=None, clock=SYSTEM_CLOCK))

    done = subprocess.run(
        [sys.executable, "-c", _STUCK_SPAWNER_CHILD, *hook_args(project, "user-prompt-submit")],
        input=payload("user_prompt_submit_plain.json"), capture_output=True, env=child_env, timeout=30, check=False,
    )

    assert done.returncode == 0 and done.stdout == b"", done.stderr
    assert project.layout.wake_token.exists(), "the wake never reached the spawner, so this proved nothing"
    assert len(markers(project)) == 1
    # The token the killed process left behind expires on its own; the next wake then succeeds.
    later = FakeClock(T0 + timedelta(days=1))
    spawner = RecordingSpawner()
    assert wake_if_pending(project.load(), spawner=spawner, clock=later) == "spawned"
    assert len(spawner.calls) == 1


_STUCK_STAGE_CHILD = """
import os, sys, time
import agent_context.hooks.entry as entry
from agent_context.store import schema

def stuck(*args, **kwargs):
    open(sys.argv[2], "w").close()  # tells the parent that this stage was really reached
    time.sleep(60)

if sys.argv[1] == "config":
    entry.load_config = stuck
else:
    schema.open_reader = stuck
entry.run_hook(sys.argv[3:], stdin_fd=0, stdout_fd=1, stderr=sys.stderr, env=os.environ, spawner=lambda token: None)
"""


@pytest.mark.parametrize("stage", ["config", "db_open"])
def test_watchdog_ends_a_prompt_hook_stuck_in_config_load_or_db_open(stage, project, child_env, tmp_path):
    fatal_index(project)  # a regular file at db_path, so the wake stage goes on to open it
    reached = tmp_path / "reached"

    done = subprocess.run(
        [sys.executable, "-c", _STUCK_STAGE_CHILD, stage, str(reached), *hook_args(project, "user-prompt-submit")],
        input=payload("user_prompt_submit_plain.json"), capture_output=True, env=child_env, timeout=30, check=False,
    )

    assert done.returncode == 0 and done.stdout == b"", done.stderr
    assert reached.exists(), "the hook never reached the stuck stage, so this proved nothing"
    # Before the configuration is loaded the watchdog reports on stderr, afterwards in worker.log.
    report = done.stderr.decode() + _worker_log(project)
    elapsed = [float(value) for value in re.findall(r"deadline: watchdog exit elapsed_ms=([0-9.]+)", report)]
    assert len(elapsed) == 1, report
    assert entry.PROMPT_DEADLINE_MS - 1 <= elapsed[0] <= entry.PROMPT_DEADLINE_MS + WATCHDOG_TOLERANCE_MS
    assert not sessions_root(project.layout).exists()  # nothing is claimed this early, so nothing is left


# --- failures all end in exit 0 and an empty stdout --------------------------------------

@pytest.mark.parametrize("argv", [["hook"], ["hook", "bogus"], ["hook", "post-tool-use", "--nope"]])
def test_bad_arguments_still_exit_zero_with_empty_stdout(argv, project, child_env):
    done = subprocess.run(
        [sys.executable, "-m", "agent_context.cli", *argv], input=b"", capture_output=True, env=child_env,
        timeout=60, check=False,
    )

    assert done.returncode == 0 and done.stdout == b""


_BAD_PAYLOADS = {"empty": b"", "not-json": b"not json", "oversized": b"x" * (MAX_PAYLOAD_BYTES + 1)}


@pytest.mark.parametrize("kind", list(_BAD_PAYLOADS))
@pytest.mark.parametrize("event", ["post-tool-use", "user-prompt-submit"])
def test_bad_payload_still_exit_zero_with_empty_stdout(event, kind, project, child_env):
    done = run_cli(hook_args(project, event), _BAD_PAYLOADS[kind], child_env)

    assert done.returncode == 0 and done.stdout == b""


def test_config_error_exits_zero_and_writes_one_stderr_line(tmp_path, child_env):
    done = run_cli(
        ["user-prompt-submit", "--config-dir", str(tmp_path / "nope"), "--local-config", str(tmp_path / "nope.yaml")],
        payload("user_prompt_submit_plain.json"), child_env,
    )

    assert done.returncode == 0 and done.stdout == b""
    assert len(done.stderr.decode().strip().splitlines()) == 1


def test_stray_print_during_handling_does_not_reach_stdout(project, monkeypatch):
    def noisy(*args, **kwargs):
        print("stray output from a dependency")

    monkeypatch.setattr(entry, "launch_session_start", noisy)

    result, stdout, stderr = _run_in_process(
        hook_args(project, "session-start"), payload("session_start_startup.json"), spawner=RecordingSpawner(),
    )

    assert result == 0 and stdout == b""
    assert "stray output from a dependency" in stderr.getvalue()
    assert sys.stdout is not stderr  # redirect_stdout restored the real stdout


# --- the logger is never muted (R11) ---------------------------------------------------------

def _worker_log(project) -> str:
    path = project.layout.logs_dir / "worker.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


class _FakeClaim:
    """Duck-types sessions.Claim for the gate: only name, release and keep are used."""

    name = "fake.seen"

    def __init__(self, release):
        self.release = release

    def keep(self):
        pass


def test_marker_release_failure_during_the_final_abort_is_logged(project, monkeypatch):
    monkeypatch.setattr(entry, "PROMPT_DEADLINE_MS", 10_000)

    def failing_release():
        raise OSError("disk went away")

    def handler(event, config, config_dir, cwd, env, clock, spawner, budget, gate):
        assert gate.adopt(_FakeClaim(failing_release))
        raise RuntimeError("handler blew up")

    monkeypatch.setattr(entry, "prompt_handler", handler)

    result, stdout, _ = _run_in_process(
        hook_args(project, "user-prompt-submit"), payload("user_prompt_submit_plain.json"), spawner=RecordingSpawner(),
    )

    log = _worker_log(project)
    assert result == 0 and stdout == b""
    assert "releasing marker fake.seen failed" in log and "disk went away" in log
    assert log.count("handler blew up") == 1  # the failure itself is reported once, not once per path


def test_watchdog_exit_while_the_main_thread_is_in_the_finally_path_is_logged(project, monkeypatch):
    import threading
    import time

    monkeypatch.setattr(entry, "PROMPT_DEADLINE_MS", 500)
    proceed = threading.Event()
    release_started = threading.Event()

    def blocked_release():
        release_started.set()
        proceed.wait(10)

    def handler(event, config, config_dir, cwd, env, clock, spawner, budget, gate):
        assert gate.adopt(_FakeClaim(blocked_release)), "the deadline passed before the handler even started"
        while gate.state == "open":
            time.sleep(0.005)  # the watchdog fires, takes the claim and blocks in its release
        assert release_started.wait(5)
        threading.Timer(0.2, proceed.set).start()  # lets the watchdog go on once main waits in finish()
        raise RuntimeError("late failure")

    monkeypatch.setattr(entry, "prompt_handler", handler)

    result, stdout, _ = _run_in_process(
        hook_args(project, "user-prompt-submit"), payload("user_prompt_submit_plain.json"), spawner=RecordingSpawner(),
    )

    log = _worker_log(project)
    assert result == 0 and stdout == b""
    assert "deadline: watchdog exit" in log  # written while main sat in gate.finish()
    assert log.count("late failure") == 1
