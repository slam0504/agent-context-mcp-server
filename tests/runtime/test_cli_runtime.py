"""The CLI on top of the coordinator (spec 6.1, 6.2, 6.8): JSON surface, backoff flags and the
four index states of manual `index --paths`. No test here may start a real worker."""
import json
import shutil
from dataclasses import replace
from datetime import timedelta

import pytest
import yaml

from agent_context.cli import main
from agent_context.runtime import coordinator, worker
from agent_context.runtime.statefiles import SYSTEM_CLOCK
from agent_context.runtime.status import StatusFile, TrackState, read_status, write_status
from agent_context.store import schema, sync


@pytest.fixture(autouse=True)
def spawned(monkeypatch):
    """Every worker the CLI would start is recorded instead."""
    calls: list[str] = []
    monkeypatch.setattr(worker, "spawn_detached", lambda config_args, layout: calls.append)
    return calls


def _cli(project, capsys, command, *extra):
    code = main([command, "--config-dir", str(project.config_dir), "--local-config", str(project.local_config), *extra])
    captured = capsys.readouterr()
    lines = captured.out.strip().splitlines()
    assert len(lines) == 1, captured.out
    assert captured.err == ""
    return code, json.loads(lines[0])


def _build(project):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()


def _requests(project):
    directory = project.layout.requests_pending_dir
    return [yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted(directory.iterdir())] if directory.exists() else []


def _markers(project):
    return sorted(path.name for path in project.layout.dirty_dir.iterdir()) if project.layout.dirty_dir.exists() else []


def _set_status(project, **fields):
    write_status(project.layout, replace(StatusFile.initial(), **fields))


def _backoff(seconds):
    return TrackState("failed", 2, SYSTEM_CLOCK.now() + timedelta(seconds=seconds), "transaction_failed", "boom", ())


# --- the JSON surface -------------------------------------------------------------------------------

def test_the_runtime_fields_are_present_on_every_command_and_neutral_on_a_clean_run(project, capsys):
    project.write_doc("a.md")
    for command, extra in (("rebuild", ()), ("reconcile", ()), ("index", ("--paths", str(project.approved / "a.md")))):
        _, payload = _cli(project, capsys, command, *extra)
        assert (payload["next_retry_after"], payload["launch"], payload["status_write_failed"], payload["disposition_failed"]) == (
            None, None, None, False,
        )


def test_a_final_status_write_failure_is_visible_although_the_outcome_is_succeeded(project, capsys, monkeypatch):
    project.write_doc("a.md")
    real = coordinator.write_status

    def failing(layout, status):
        if status.state == "idle":
            raise OSError(28, "No space left on device")
        real(layout, status)

    monkeypatch.setattr(coordinator, "write_status", failing)

    code, payload = _cli(project, capsys, "rebuild")

    assert code == 0
    assert (payload["outcome"], payload["status_write_failed"], payload["disposition_failed"]) == ("succeeded", "final", False)
    assert payload["launch"] is None


def test_a_failed_disposition_is_visible_although_the_outcome_is_succeeded(project, capsys, monkeypatch):
    project.write_doc("a.md")

    def failing(layout, dispositions):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(coordinator, "apply_dispositions", failing)

    code, payload = _cli(project, capsys, "rebuild")

    assert code == 0
    assert (payload["outcome"], payload["disposition_failed"], payload["status_write_failed"]) == ("succeeded", True, None)


def test_a_state_directory_that_cannot_be_written_is_a_failed_json_not_a_traceback(project, capsys):
    project.state_dir.write_text("a file where the state directory should be", encoding="utf-8")

    code, payload = _cli(project, capsys, "index", "--paths", str(project.approved / "a.md"))

    assert code == 1
    assert (payload["outcome"], payload["reason_code"], payload["status_write_failed"]) == ("failed", "state_io_failed", None)


def test_an_initial_status_write_failure_is_the_one_that_says_state_write_failed(project, capsys, monkeypatch):
    project.write_doc("a.md")
    real = coordinator.write_status

    def failing(layout, status):
        if status.state == "running":
            raise OSError(28, "No space left on device")
        real(layout, status)

    monkeypatch.setattr(coordinator, "write_status", failing)

    code, payload = _cli(project, capsys, "rebuild")

    assert code == 1
    assert (payload["outcome"], payload["reason_code"], payload["status_write_failed"]) == ("failed", "state_write_failed", "initial")


@pytest.mark.parametrize("command", ["rebuild", "reconcile"])
@pytest.mark.parametrize("state", ["newer", "unrecognized"])
def test_a_manual_full_sync_on_a_fatal_index_fails_with_exit_1_and_leaves_the_file_alone(project, capsys, spawned, make_db, command, state):
    project.write_doc("a.md")
    if state == "newer":
        make_db(project.db_path, schema_version=schema.SCHEMA_VERSION + 1)
    else:
        project.db_path.parent.mkdir(parents=True)
        project.db_path.write_bytes(b"not an sqlite database\n" * 8)
    before = project.db_path.read_bytes()

    code, payload = _cli(project, capsys, command)

    assert code == 1
    assert (payload["outcome"], payload["reason_code"]) == ("failed", "schema_newer" if state == "newer" else "schema_mismatch")
    assert str(project.db_path) in payload["message"]
    assert payload["launch"] is None and spawned == []
    assert project.db_path.read_bytes() == before


@pytest.mark.parametrize("index", ["missing", "ok"])
def test_reconcile_of_an_unknown_source_exits_2_and_leaves_no_request(project, capsys, spawned, index):
    project.write_doc("a.md")
    if index == "ok":
        _build(project)

    code, payload = _cli(project, capsys, "reconcile", "--source", "nope")

    assert code == 2
    assert (payload["outcome"], payload["reason_code"]) == ("failed", "config_error")
    assert "nope" in payload["message"]
    assert _requests(project) == [] and spawned == []


# --- index --paths over the four index states (C20) --------------------------------------------------

def test_index_on_a_usable_index_processes_the_marker_and_leaves_no_request(project, capsys):
    _build(project)
    project.write_doc("b.md")

    code, payload = _cli(project, capsys, "index", "--paths", str(project.approved / "b.md"))

    assert code == 0 and payload["outcome"] == "succeeded"
    assert payload["processed"] == [["approved-memory", "b.md"]]
    assert _markers(project) == [] and _requests(project) == []


@pytest.fixture
def full_sync_cores_forbidden(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("manual index must never run a full sync")

    monkeypatch.setattr(coordinator, "rebuild_locked", forbidden)
    monkeypatch.setattr(coordinator, "reconcile_locked", forbidden)
    monkeypatch.setattr(sync, "rebuild_locked", forbidden)
    monkeypatch.setattr(sync, "reconcile_locked", forbidden)


def test_index_without_an_index_defers_keeps_the_marker_and_asks_for_a_first_build(project, capsys, spawned, full_sync_cores_forbidden):
    project.write_doc("a.md")

    code, payload = _cli(project, capsys, "index", "--paths", str(project.approved / "a.md"))

    assert code == 0
    assert (payload["outcome"], payload["reason_code"], payload["launch"]) == ("deferred", "no_index", "spawned")
    assert len(spawned) == 1 and len(_markers(project)) == 1
    [request] = _requests(project)
    assert (request["operation"], request["scope"], request["reasons"]) == ("reconcile", "all", ["no_index"])
    assert not project.db_path.exists() and not project.layout.status.exists()


def test_index_on_an_older_index_defers_and_asks_for_the_upgrade(project, capsys, spawned, make_db, full_sync_cores_forbidden):
    project.write_doc("a.md")
    make_db(project.db_path, schema_version=0)

    code, payload = _cli(project, capsys, "index", "--paths", str(project.approved / "a.md"))

    assert code == 0
    assert (payload["outcome"], payload["reason_code"], payload["launch"]) == ("deferred", "schema_mismatch", "spawned")
    [request] = _requests(project)
    assert (request["operation"], request["reasons"]) == ("rebuild", ["schema_mismatch"])
    assert len(_markers(project)) == 1


@pytest.mark.parametrize(
    ("state", "reason"), [("newer", "schema_newer"), ("unrecognized", "schema_mismatch")],
)
def test_index_on_a_fatal_index_only_leaves_the_marker(project, capsys, spawned, make_db, full_sync_cores_forbidden, state, reason):
    project.write_doc("a.md")
    if state == "newer":
        make_db(project.db_path, schema_version=schema.SCHEMA_VERSION + 1)
    else:
        project.db_path.parent.mkdir(parents=True)
        project.db_path.write_bytes(b"not an sqlite database\n" * 8)
    before = project.db_path.read_bytes()

    code, payload = _cli(project, capsys, "index", "--paths", str(project.approved / "a.md"))

    assert code == 0
    assert (payload["outcome"], payload["reason_code"], payload["launch"]) == ("deferred", reason, None)
    assert spawned == [] and _requests(project) == [] and len(_markers(project)) == 1
    assert project.db_path.read_bytes() == before


def test_index_inside_the_incremental_backoff_only_leaves_the_marker(project, capsys, spawned):
    _build(project)
    project.write_doc("b.md")
    _set_status(project, incremental=_backoff(120))

    code, payload = _cli(project, capsys, "index", "--paths", str(project.approved / "b.md"))

    assert code == 0
    assert (payload["outcome"], payload["reason_code"]) == ("deferred", "backoff")
    assert payload["next_retry_after"] is not None
    assert len(_markers(project)) == 1 and spawned == []


def test_index_has_no_ignore_backoff_flag(project, capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["index", "--config-dir", str(project.config_dir), "--local-config", str(project.local_config),
              "--paths", "a.md", "--ignore-backoff"])
    assert excinfo.value.code == 2
    assert "--ignore-backoff" in capsys.readouterr().err


# --- reconcile / rebuild and the backoff (C10) --------------------------------------------------------

def test_reconcile_inside_the_backoff_leaves_its_request_and_says_when_to_come_back(project, capsys, spawned):
    _build(project)
    _set_status(project, full_sync=_backoff(300))

    code, payload = _cli(project, capsys, "reconcile")

    assert code == 0
    assert (payload["outcome"], payload["reason_code"]) == ("deferred", "backoff")
    assert payload["next_retry_after"] is not None
    assert len(_requests(project)) == 1
    assert read_status(project.layout).full_sync.consecutive_failures == 2
    assert spawned == []


def test_reconcile_ignore_backoff_runs_and_the_marker_stage_of_the_same_lease_ignores_the_backoff_too(project, capsys):
    _build(project)
    project.write_doc("b.md")
    from agent_context.runtime.launch import record_paths

    record_paths(project.load(), project.layout, [project.approved / "b.md"], cwd=project.root, reason="test", tool=None, clock=SYSTEM_CLOCK)
    _set_status(project, full_sync=_backoff(300), incremental=_backoff(300))

    code, payload = _cli(project, capsys, "reconcile", "--ignore-backoff")

    assert code == 0 and payload["outcome"] == "succeeded"
    assert payload["processed"] == [["approved-memory", "b.md"]]
    status = read_status(project.layout)
    assert status.full_sync.consecutive_failures == 0 and status.incremental.consecutive_failures == 0
    assert _requests(project) == [] and _markers(project) == []


def test_rebuild_ignore_backoff_is_accepted(project, capsys):
    _build(project)
    _set_status(project, full_sync=_backoff(300))

    code, payload = _cli(project, capsys, "rebuild", "--ignore-backoff")

    assert code == 0 and payload["outcome"] == "succeeded"


def test_ignore_backoff_reaches_the_coordinator(project, capsys, monkeypatch):
    seen = []

    def fake(config, request, *, spawner, clock=None):
        seen.append(request)
        return coordinator.CoordinatorResult("succeeded", None, None, None, None, None, None, False)

    monkeypatch.setattr(coordinator, "run_writer", fake)

    _cli(project, capsys, "rebuild", "--ignore-backoff")
    _cli(project, capsys, "reconcile", "--source", "x")

    assert seen == [
        coordinator.RunRequest("manual_rebuild", ignore_backoff=True),
        coordinator.RunRequest("manual_reconcile", sources=("x",)),
    ]


def test_rebuild_failure_leaves_its_request_and_charges_the_full_sync_track(project, capsys):
    project.write_doc("a.md")
    shutil.rmtree(project.approved)

    code, payload = _cli(project, capsys, "rebuild")

    assert code == 1 and (payload["outcome"], payload["reason_code"]) == ("failed", "incomplete_run")
    assert len(_requests(project)) == 1 and _requests(project)[0]["operation"] == "rebuild"
    assert read_status(project.layout).full_sync.consecutive_failures == 1
    assert payload["next_retry_after"] is not None


def test_a_busy_writer_lock_is_a_deferred_exit_zero(project, capsys):
    from agent_context.store.lock import WriterLock

    _build(project)
    with WriterLock(project.layout.writer_lock):
        code, payload = _cli(project, capsys, "reconcile")

    assert code == 0 and (payload["outcome"], payload["reason_code"]) == ("deferred", "lock_busy")


def test_a_sync_core_that_raises_is_a_failed_json_with_exit_1_not_a_traceback(project, capsys, monkeypatch):
    _build(project)
    project.write_doc("b.md")

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(coordinator, "reconcile_locked", boom)

    code, payload = _cli(project, capsys, "reconcile")

    assert code == 1
    assert (payload["outcome"], payload["reason_code"], payload["status_write_failed"]) == ("failed", "internal_error", None)
    assert "RuntimeError" in payload["message"]
    assert payload["next_retry_after"] is not None
    status = read_status(project.layout)
    assert status.state == "idle" and status.full_sync.consecutive_failures == 1
    assert len(_requests(project)) == 1
