"""spawn_detached's command line and worker_main's guarantees: it always returns 0, writes only
to the log, and releases its token on every path."""
import json
import os
import subprocess
import sys

import pytest

from agent_context.cli import build_parser, main
from agent_context.runtime import coordinator, worker
from agent_context.runtime.pending import create_request
from agent_context.runtime.wake import read_token, try_launch
from agent_context.runtime.worker import spawn_detached, worker_main
from agent_context.runtime.worklog import LOG_MAX_BYTES
from agent_context.store import schema, sync
from agent_context.store.lock import WriterLock


def _log(project):
    path = project.layout.logs_dir / "worker.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _start(project, spawner, clock):
    """What a launcher does: a live token, then a worker is started with its id."""
    project.layout.ensure_dirs()
    assert try_launch(project.layout, project.load().local.wake, spawner, clock=clock) == "spawned"
    return spawner.calls[-1]


def _work(project, token_id, spawner, clock):
    return worker_main(project.config_dir, project.local_config, token_id, project.state_dir, clock=clock, spawner=spawner)


# --- spawn_detached ------------------------------------------------------------------------------

class FakePopen:
    instances: list["FakePopen"] = []

    def __init__(self, argv, **kwargs):
        self.argv, self.kwargs = argv, kwargs
        FakePopen.instances.append(self)


@pytest.fixture
def fake_popen(monkeypatch):
    FakePopen.instances = []
    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    return FakePopen


def test_the_worker_is_started_detached_with_no_stdin_and_the_log_as_its_output(layout, fake_popen):
    spawn = spawn_detached(("--config-dir", "/c", "--local-config", "/l.yaml"), layout)

    spawn("token-1")

    [popen] = fake_popen.instances
    assert popen.argv == [
        sys.executable, "-m", "agent_context.cli", "worker", "--token-id", "token-1",
        "--state-dir", str(layout.root), "--config-dir", "/c", "--local-config", "/l.yaml",
    ]
    kwargs = popen.kwargs
    assert kwargs["start_new_session"] is True and kwargs["close_fds"] is True
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["stdout"] == kwargs["stderr"]
    with pytest.raises(OSError):
        os.fstat(kwargs["stdout"])


def test_the_log_descriptor_is_closed_even_when_the_process_cannot_be_started(layout, monkeypatch):
    seen = []

    def boom(argv, **kwargs):
        seen.append(kwargs["stdout"])
        raise FileNotFoundError("no such interpreter")

    monkeypatch.setattr(subprocess, "Popen", boom)

    with pytest.raises(FileNotFoundError):
        spawn_detached((), layout)("t")

    with pytest.raises(OSError):
        os.fstat(seen[0])


def test_starting_a_worker_moves_an_oversized_log_aside_and_keeps_one_backup(layout, fake_popen):
    layout.logs_dir.mkdir(parents=True, exist_ok=True)
    (layout.logs_dir / "worker.log").write_bytes(b"x" * (LOG_MAX_BYTES + 1))

    spawn_detached((), layout)("t")

    assert sorted(path.name for path in layout.logs_dir.iterdir()) == ["worker.log", "worker.log.1"]
    assert (layout.logs_dir / "worker.log").stat().st_size == 0
    assert (layout.logs_dir / "worker.log.1").stat().st_size == LOG_MAX_BYTES + 1


# --- worker_main ---------------------------------------------------------------------------------

def test_a_worker_does_the_pending_work_and_releases_its_token(project, spawner, clock, put_marker, capfd):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))
    token_id = _start(project, spawner, clock)

    assert _work(project, token_id, spawner, clock) == 0

    assert project.db_path.exists()
    assert read_token(project.layout) is None
    assert list(project.layout.dirty_dir.iterdir()) == []
    assert f"worker started token={token_id} sid=" in _log(project)
    captured = capfd.readouterr()
    assert captured.out == "" and captured.err == ""


def test_a_slow_start_is_written_to_the_log_but_the_work_is_still_done(project, spawner, clock):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    create_request(project.layout, operation="rebuild", scope="all", sources=(), reasons=("x",), clock=clock)
    token_id = _start(project, spawner, clock)
    clock.advance(6)

    assert _work(project, token_id, spawner, clock) == 0

    assert "over wake.spawn_timeout_seconds=5" in _log(project)
    assert project.db_path.exists()


def test_a_start_within_the_limit_is_not_reported(project, spawner, clock):
    token_id = _start(project, spawner, clock)
    clock.advance(5)

    _work(project, token_id, spawner, clock)

    assert "spawn_timeout" not in _log(project)


def test_a_configuration_that_vanished_after_the_spawn_is_logged_and_the_token_still_released(project, spawner, clock, put_marker, capfd):
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))
    token_id = _start(project, spawner, clock)
    project.local_config.unlink()

    assert _work(project, token_id, spawner, clock) == 0

    assert "cannot load the configuration" in _log(project)
    assert read_token(project.layout) is None
    assert len(list(project.layout.dirty_dir.iterdir())) == 1
    assert not project.db_path.exists()
    captured = capfd.readouterr()
    assert captured.out == "" and captured.err == ""


def test_a_configuration_with_another_state_dir_is_not_obeyed_and_the_token_is_released_by_the_command_line_value(
    project, spawner, clock, tmp_path,
):
    token_id = _start(project, spawner, clock)
    other = tmp_path / "other-state"
    text = project.local_config.read_text(encoding="utf-8").replace(str(project.state_dir), str(other))
    project.local_config.write_text(text, encoding="utf-8")

    assert _work(project, token_id, spawner, clock) == 0

    assert "differs from --state-dir" in _log(project)
    assert read_token(project.layout) is None
    assert not other.exists()


def test_a_crash_inside_the_run_is_logged_with_its_traceback_and_the_token_is_released(project, spawner, clock, monkeypatch, capfd):
    token_id = _start(project, spawner, clock)

    def explode(config, request, *, spawner, clock):
        raise RuntimeError("bug in the coordinator")

    monkeypatch.setattr(coordinator, "run_writer", explode)

    assert _work(project, token_id, spawner, clock) == 0

    log = _log(project)
    assert "worker failed" in log and "bug in the coordinator" in log and "Traceback" in log
    assert read_token(project.layout) is None
    captured = capfd.readouterr()
    assert captured.out == "" and captured.err == ""


def test_a_worker_that_times_out_on_the_lock_hands_over_to_a_new_worker(make_project, spawner, clock, put_marker):
    project = make_project(wake={"lock_wait_seconds": 1})
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))
    token_id = _start(project, spawner, clock)

    with WriterLock(project.layout.writer_lock):
        assert _work(project, token_id, spawner, clock) == 0

    assert len(spawner.calls) == 2 and spawner.calls[1] != token_id
    assert read_token(project.layout).token_id == spawner.calls[1]


def test_a_worker_that_times_out_does_not_start_another_when_the_index_is_fatal(make_project, spawner, clock, put_marker, make_db):
    project = make_project(wake={"lock_wait_seconds": 1})
    make_db(project.db_path, schema_version=schema.SCHEMA_VERSION + 1)
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))
    token_id = _start(project, spawner, clock)

    with WriterLock(project.layout.writer_lock):
        assert _work(project, token_id, spawner, clock) == 0

    assert spawner.calls == [token_id]
    assert read_token(project.layout) is None
    assert len(list(project.layout.dirty_dir.iterdir())) == 1


# --- the hidden command ------------------------------------------------------------------------

def test_the_worker_command_passes_its_arguments_to_worker_main_and_returns_its_exit_code(monkeypatch, tmp_path):
    seen = {}

    def fake_worker_main(config_dir, local_config, token_id, state_dir):
        seen.update(config_dir=config_dir, local_config=local_config, token_id=token_id, state_dir=state_dir)
        return 0

    monkeypatch.setattr(worker, "worker_main", fake_worker_main)

    code = main(["worker", "--token-id", "t1", "--state-dir", str(tmp_path / "s"), "--config-dir", str(tmp_path / "c"),
                 "--local-config", str(tmp_path / "l.yaml")])

    assert code == 0
    assert seen == {"config_dir": tmp_path / "c", "local_config": tmp_path / "l.yaml", "token_id": "t1", "state_dir": tmp_path / "s"}


def test_the_worker_command_needs_a_token_and_a_state_dir(capsys):
    for argv in (["worker"], ["worker", "--token-id", "t"], ["worker", "--state-dir", "/x"]):
        with pytest.raises(SystemExit) as excinfo:
            main(argv)
        assert excinfo.value.code == 2
    capsys.readouterr()


def test_the_worker_command_is_not_advertised_in_the_help():
    text = build_parser().format_help()
    assert "worker" not in text
    assert "reconcile" in text


# --- the worker dispatch happens before the heavy imports (final review M4) -------------------------

_HEAVY = ("agent_context.pipeline", "agent_context.ownership.identity", "agent_context.config.loader")

_DISPATCH_PROBE = """
import json, sys

heavy = json.loads(sys.argv[1])
import agent_context.cli as cli
import agent_context.runtime.worker as worker

seen = {}

def fake_worker_main(*args, **kwargs):
    seen["loaded"] = sorted(name for name in heavy if name in sys.modules)
    return 0

worker.worker_main = fake_worker_main
code = cli.main(["worker", "--token-id", "t", "--state-dir", sys.argv[2]])
print(json.dumps({"code": code, **seen}))
"""

_BROKEN_IMPORT_PROBE = """
import sys

for name in ("agent_context.pipeline", "agent_context.ownership.identity"):
    sys.modules[name] = None  # importing it now raises ImportError

import agent_context.cli as cli

sys.exit(cli.main([
    "worker", "--token-id", sys.argv[1], "--state-dir", sys.argv[2],
    "--config-dir", sys.argv[3], "--local-config", sys.argv[4],
]))
"""


def test_the_worker_command_reaches_worker_main_before_any_heavy_module_is_imported(project, child_env):
    completed = subprocess.run(
        [sys.executable, "-c", _DISPATCH_PROBE, json.dumps(_HEAVY), str(project.state_dir)],
        env=child_env, capture_output=True, text=True, check=False,
    )

    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout.strip().splitlines()[-1])
    assert report == {"code": 0, "loaded": []}


def test_an_import_failure_in_a_heavy_module_cannot_stop_the_worker_from_releasing_its_token(project, spawner, clock, child_env):
    token_id = _start(project, spawner, clock)
    assert read_token(project.layout) is not None

    completed = subprocess.run(
        [sys.executable, "-c", _BROKEN_IMPORT_PROBE, token_id, str(project.state_dir), str(project.config_dir), str(project.local_config)],
        env=child_env, capture_output=True, text=True, check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert read_token(project.layout) is None
    assert "worker failed" in _log(project)
