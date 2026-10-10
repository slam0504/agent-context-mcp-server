"""Spec 8.2 concurrency rows for the marker / request / wake / track protocol. Real
subprocesses; every ordering is fixed by ready-files and go-files, never by sleeping. Children
use a fixed clock, so what counts as a live token or a fresh heartbeat is decided by the test."""
import json
from dataclasses import replace

import yaml

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.pending import create_request, new_marker, pending_summary, write_marker
from agent_context.runtime.status import TrackState, read_status
from agent_context.runtime.wake import read_token, try_launch
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump

HOOK_CHILD = """
config = load_config(Path(sys.argv[1]), Path(sys.argv[2]))
directory, name, spawn_log, entry = sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6]
from agent_context.runtime import launch

rendezvous(directory, name)
spawner = FileSpawner(spawn_log)
if entry == "post_tool_use":
    outcome = launch.launch_post_tool_use(
        config, [Path(sys.argv[7])], cwd=Path(sys.argv[8]), tool="Edit", spawner=spawner, clock=FixedClock(),
    )
elif entry == "session_start":
    outcome = launch.launch_session_start(config, spawner=spawner, clock=FixedClock())
else:
    outcome = launch.wake_if_pending(config, spawner=spawner, clock=FixedClock())
print(outcome)
"""

CLAIM_CHILD = """
from agent_context.runtime.pending import claim, new_run_id
from agent_context.runtime.statefiles import StateLayout

layout = StateLayout(Path(sys.argv[1]))
rendezvous(sys.argv[2], sys.argv[3])
claimed = claim(
    layout, new_run_id(FixedClock()), claim_requests=False, full_scope=True, sources=None, allow_rebuild=False,
    claim_markers=True, unknown=(),
)
print(json.dumps(sorted(item.key for item in claimed.markers)))
"""

BLOCKED_WRITER_CHILD = """
config = load_config(Path(sys.argv[1]), Path(sys.argv[2]))
directory, spawn_log, stage = sys.argv[3], sys.argv[4], sys.argv[5]
from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer

real_reconcile, real_markers = coordinator.reconcile_locked, coordinator.index_marker_paths_locked

def hold(label, real):
    def wrapper(*args, **kwargs):
        touch(Path(directory) / ("entered-" + label))
        wait_for(Path(directory) / "release")
        return real(*args, **kwargs)
    return wrapper

coordinator.reconcile_locked = hold("reconcile", real_reconcile)
coordinator.index_marker_paths_locked = hold("markers", real_markers)
result = run_writer(config, RunRequest("worker"), spawner=FileSpawner(spawn_log), clock=FixedClock())
print(json.dumps({"outcome": result.outcome, "launch": result.launch}))
"""

TIMED_OUT_WORKER_CHILD = """
config = load_config(Path(sys.argv[1]), Path(sys.argv[2]))
directory, spawn_log, token_id = sys.argv[3], sys.argv[4], sys.argv[5]
from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.store.lock import WriterLockBusy

class LockWaitThatTimesOutWhenTold:
    # Stands in for WriterLock(wait_seconds=...) running out of time: the wait "ends" exactly
    # when the parent says so, which is what lets the test place it after the writer's re-check.
    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        touch(Path(directory) / "x-waiting")
        wait_for(Path(directory) / "x-proceed")
        raise WriterLockBusy("simulated: the wait for the writer lock ran out")

coordinator.WriterLock = LockWaitThatTimesOutWhenTold
result = run_writer(config, RunRequest("worker", wait_seconds=5, token_id=token_id), spawner=FileSpawner(spawn_log), clock=FixedClock())
print(json.dumps({"outcome": result.outcome, "reason": result.reason_code, "launch": result.launch}))
"""

MANUAL_INDEX_CHILD = """
config = load_config(Path(sys.argv[1]), Path(sys.argv[2]))
directory, name, spawn_log, target = sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6]
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.launch import record_paths
from agent_context.runtime.statefiles import StateLayout

layout = StateLayout.for_config(config)
rendezvous(directory, name)
record_paths(config, layout, [Path(target)], cwd=Path(sys.argv[7]), reason="manual_index", tool=None, clock=FixedClock())
result = run_writer(config, RunRequest("manual_index", wait_seconds=60), spawner=FileSpawner(spawn_log), clock=FixedClock())
print(json.dumps({"outcome": result.outcome, "documents": sorted(item[1] for item in (result.incremental.processed if result.incremental else ()))}))
"""

# A launcher that loses the race for wake.lock gives up after guard_wait_ms and reports
# guard_busy. On a loaded machine 50 ms is not a safe margin for a test that counts outcomes.
RACING_LAUNCHERS = {"guard_wait_ms": 10_000}


def _dump(db_path):
    conn = schema.open_reader(db_path)
    try:
        return canonical_dump(conn)
    finally:
        conn.close()


def _reference_dump(project, tmp_path):
    config = project.load()
    reference = replace(config, local=replace(config.local, state_dir=tmp_path / "reference", db_path=tmp_path / "reference" / "index.db"))
    assert sync.rebuild(reference).outcome == "succeeded"
    return _dump(reference.local.db_path)


def _lines(path):
    return path.read_text(encoding="utf-8").split() if path.exists() else []


def _requests(project):
    return [yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted(project.layout.requests_pending_dir.iterdir())]


def _markers(project):
    return sorted(path.name for path in project.layout.dirty_dir.iterdir())


def _build(project, *names):
    for name in names or ("a.md",):
        project.write_doc(name)
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()


def _release_together(directory, wait_for_file, names):
    for name in names:
        wait_for_file(directory / f"ready-{name}")
    (directory / "go").write_text("1")


# --- hooks racing ----------------------------------------------------------------------------------

def test_two_hooks_firing_together_leave_both_markers_and_start_exactly_one_worker(
    make_project, start_child, finish_child, wait_for_file, tmp_path,
):
    project = make_project(wake=RACING_LAUNCHERS)
    _build(project, "a.md", "b.md")
    project.write_doc("a.md", "Edited a.\n")
    project.write_doc("b.md", "Edited b.\n")
    directory, spawn_log = tmp_path / "rendezvous", tmp_path / "spawns.log"
    directory.mkdir()
    children = [
        start_child(HOOK_CHILD, project.config_dir, project.local_config, directory, name, spawn_log, "post_tool_use", project.approved / name, project.root)
        for name in ("a.md", "b.md")
    ]
    _release_together(directory, wait_for_file, ("a.md", "b.md"))

    outcomes = sorted(finish_child(child).strip() for child in children)

    assert outcomes == ["already_pending", "spawned"]
    assert len(_markers(project)) == 2
    assert _lines(spawn_log) == [read_token(project.layout).token_id]


def test_two_hooks_for_the_same_file_leave_one_marker(make_project, start_child, finish_child, wait_for_file, tmp_path):
    project = make_project(wake=RACING_LAUNCHERS)
    _build(project)
    directory, spawn_log = tmp_path / "rendezvous", tmp_path / "spawns.log"
    directory.mkdir()
    children = [
        start_child(HOOK_CHILD, project.config_dir, project.local_config, directory, f"p{i}", spawn_log, "post_tool_use", project.approved / "a.md", project.root)
        for i in range(2)
    ]
    _release_together(directory, wait_for_file, ("p0", "p1"))

    for child in children:
        finish_child(child)

    assert len(_markers(project)) == 1 and len(_lines(spawn_log)) == 1


def test_two_session_starts_together_leave_a_covering_request_and_start_one_worker(make_project, start_child, finish_child, wait_for_file, tmp_path):
    project = make_project(wake=RACING_LAUNCHERS)
    _build(project)
    directory, spawn_log = tmp_path / "rendezvous", tmp_path / "spawns.log"
    directory.mkdir()
    children = [
        start_child(HOOK_CHILD, project.config_dir, project.local_config, directory, f"s{i}", spawn_log, "session_start")
        for i in range(2)
    ]
    _release_together(directory, wait_for_file, ("s0", "s1"))

    outcomes = sorted(finish_child(child).strip() for child in children)

    assert outcomes == ["already_pending", "spawned"]
    # Both may pass the coverage check before either creates; a duplicate is harmless (merged by the writer).
    assert len(_requests(project)) in (1, 2) and len(_lines(spawn_log)) == 1


def test_many_different_triggers_at_once_start_a_single_worker(make_project, start_child, finish_child, wait_for_file, tmp_path, put_marker):
    project = make_project(wake=RACING_LAUNCHERS)
    _build(project, "a.md", "b.md")
    project.write_doc("a.md", "Edited a.\n")
    put_marker(project.layout, project.canonical("a.md"))
    directory, spawn_log = tmp_path / "rendezvous", tmp_path / "spawns.log"
    directory.mkdir()
    plan = [("hook-a", "post_tool_use", "a.md"), ("hook-b", "post_tool_use", "b.md"), ("start-1", "session_start", None),
            ("start-2", "session_start", None), ("prompt-1", "wake_if_pending", None), ("prompt-2", "wake_if_pending", None)]
    children = []
    for name, entry, target in plan:
        extra = (project.approved / target, project.root) if target else ()
        children.append(start_child(HOOK_CHILD, project.config_dir, project.local_config, directory, name, spawn_log, entry, *extra))
    _release_together(directory, wait_for_file, [name for name, _, _ in plan])

    outcomes = [finish_child(child).strip() for child in children]

    assert outcomes.count("spawned") == 1
    assert set(outcomes) <= {"spawned", "already_pending"}
    assert _lines(spawn_log) == [read_token(project.layout).token_id]


def test_two_markers_claimed_by_two_processes_at_once_are_claimed_exactly_once(project, start_child, finish_child, wait_for_file, tmp_path, clock):
    project.layout.ensure_dirs()
    keys = []
    for index in range(40):
        marker = new_marker(project.approved / f"doc-{index:02d}.md", reason="test", tool=None, clock=clock)
        write_marker(project.layout, marker)
        keys.append(marker.key)
    directory = tmp_path / "rendezvous"
    directory.mkdir()
    children = [start_child(CLAIM_CHILD, project.state_dir, directory, f"c{i}") for i in range(2)]
    _release_together(directory, wait_for_file, ("c0", "c1"))

    claimed = [json.loads(finish_child(child)) for child in children]

    assert sorted(claimed[0] + claimed[1]) == sorted(keys)
    assert set(claimed[0]).isdisjoint(claimed[1])
    assert _markers(project) == []
    assert len(list(project.layout.processing_dir.iterdir())) == 40


def test_two_manual_index_runs_at_once_both_succeed_and_nothing_is_left(project, start_child, finish_child, wait_for_file, tmp_path):
    _build(project, "a.md")
    project.write_doc("b.md")
    project.write_doc("c.md")
    directory, spawn_log = tmp_path / "rendezvous", tmp_path / "spawns.log"
    directory.mkdir()
    children = [
        start_child(MANUAL_INDEX_CHILD, project.config_dir, project.local_config, directory, name, spawn_log, project.approved / name, project.root)
        for name in ("b.md", "c.md")
    ]
    _release_together(directory, wait_for_file, ("b.md", "c.md"))

    results = [json.loads(finish_child(child)) for child in children]

    assert [result["outcome"] for result in results] == ["succeeded", "succeeded"]
    assert sorted(item["relative_path"] for item in _dump(project.db_path)["documents"]) == ["a.md", "b.md", "c.md"]
    summary = pending_summary(project.layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.processing) == (0, 0, 0)
    assert len(_lines(spawn_log)) <= 1


# --- a writer running while the world changes ---------------------------------------------------------

def test_work_that_appears_while_a_writer_runs_survives_and_is_woken_for_after_the_release(
    project, start_child, finish_child, wait_for_file, tmp_path, clock, put_marker, spawner,
):
    _build(project)
    project.write_doc("a.md", "Edited.\n")
    project.write_doc("b.md")
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)
    directory, spawn_log = tmp_path / "rendezvous", tmp_path / "spawns.log"
    directory.mkdir()
    writer = start_child(BLOCKED_WRITER_CHILD, project.config_dir, project.local_config, directory, spawn_log, "reconcile")
    wait_for_file(directory / "entered-reconcile")

    late_request = create_request(
        project.layout, operation="reconcile", scope="all", sources=(), reasons=("late",), clock=clock,
    )
    put_marker(project.layout, project.canonical("b.md"))
    (directory / "release").write_text("1")
    report = json.loads(finish_child(writer))

    assert report == {"outcome": "succeeded", "launch": "spawned"}
    assert [request["reasons"] for request in _requests(project)] == [["late"]]
    assert _markers(project) != []
    assert _lines(spawn_log) == [read_token(project.layout).token_id]

    result = run_writer(project.load(), RunRequest("worker", token_id=_lines(spawn_log)[0]), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded"
    summary = pending_summary(project.layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.processing) == (0, 0, 0)
    assert _dump(project.db_path) == _reference_dump(project, tmp_path)
    assert late_request.request_id not in "".join(path.name for path in project.layout.requests_pending_dir.iterdir())


def test_a_writer_that_released_just_before_a_waiting_worker_gives_up_still_leaves_someone_responsible(
    project, start_child, finish_child, wait_for_file, tmp_path, clock, put_marker, spawner,
):
    """C12 / focus 3(b): the writer's re-check sees the waiting worker's token and starts nobody;
    the worker then gives up. The worker's own re-check after removing its token must pick the
    pending work up."""
    _build(project)
    project.write_doc("a.md", "Edited.\n")
    project.write_doc("b.md")
    put_marker(project.layout, project.canonical("a.md"))
    assert try_launch(project.layout, project.load().local.wake, spawner, clock=clock) == "spawned"
    old_token = spawner.calls[0]
    directory = tmp_path / "rendezvous"
    directory.mkdir()
    writer_log, worker_log = tmp_path / "writer-spawns.log", tmp_path / "worker-spawns.log"

    writer = start_child(BLOCKED_WRITER_CHILD, project.config_dir, project.local_config, directory, writer_log, "markers")
    wait_for_file(directory / "entered-markers")
    put_marker(project.layout, project.canonical("b.md"))
    waiting = start_child(TIMED_OUT_WORKER_CHILD, project.config_dir, project.local_config, directory, worker_log, old_token)
    wait_for_file(directory / "x-waiting")

    (directory / "release").write_text("1")
    writer_report = json.loads(finish_child(writer))

    assert writer_report == {"outcome": "succeeded", "launch": "already_pending"}
    assert _lines(writer_log) == [] and read_token(project.layout).token_id == old_token

    (directory / "x-proceed").write_text("1")
    worker_report = json.loads(finish_child(waiting))

    assert worker_report == {"outcome": "deferred", "reason": "lock_busy", "launch": "spawned"}
    new_token = read_token(project.layout).token_id
    assert new_token != old_token and _lines(worker_log) == [new_token]

    result = run_writer(project.load(), RunRequest("worker", token_id=new_token), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded"
    summary = pending_summary(project.layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.processing) == (0, 0, 0)
    assert _dump(project.db_path) == _reference_dump(project, tmp_path)


# --- request merging (in process, real cores) ------------------------------------------------------------

class CoreCalls:
    def __init__(self, monkeypatch):
        self.calls: list[str] = []
        real_rebuild, real_reconcile = coordinator.rebuild_locked, coordinator.reconcile_locked

        def rebuild(config, lease, **kwargs):
            self.calls.append("rebuild")
            return real_rebuild(config, lease, **kwargs)

        def reconcile(config, lease, **kwargs):
            self.calls.append("reconcile")
            return real_reconcile(config, lease, **kwargs)

        monkeypatch.setattr(coordinator, "rebuild_locked", rebuild)
        monkeypatch.setattr(coordinator, "reconcile_locked", reconcile)


def test_a_rebuild_request_wins_over_a_reconcile_request_and_both_are_consumed(project, spawner, clock, monkeypatch):
    _build(project)
    core = CoreCalls(monkeypatch)
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)
    create_request(project.layout, operation="rebuild", scope="all", sources=(), reasons=("manual",), clock=clock)

    result = run_writer(project.load(), RunRequest("worker"), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded" and core.calls == ["rebuild"]
    assert _requests(project) == []


def test_without_an_index_any_request_means_the_first_build(project, spawner, clock, monkeypatch):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    core = CoreCalls(monkeypatch)
    create_request(project.layout, operation="reconcile", scope="sources", sources=("approved-memory",), reasons=("manual",), clock=clock)

    result = run_writer(project.load(), RunRequest("worker"), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded" and core.calls == ["rebuild"]
    assert project.db_path.exists() and _requests(project) == []


def test_a_failed_rebuild_is_retried_as_a_rebuild_never_as_a_reconcile(project, spawner, clock, monkeypatch):
    _build(project)
    core = CoreCalls(monkeypatch)
    project.write_doc("a.md", "Edited.\n")
    hidden = project.root / "approved-hidden"
    project.approved.rename(hidden)

    failed = run_writer(project.load(), RunRequest("manual_rebuild"), spawner=spawner, clock=clock)

    assert failed.outcome == "failed" and core.calls == ["rebuild"]
    [request] = _requests(project)
    assert request["operation"] == "rebuild"
    assert read_status(project.layout).full_sync.consecutive_failures == 1

    hidden.rename(project.approved)
    clock.advance(31)
    retried = run_writer(project.load(), RunRequest("worker"), spawner=spawner, clock=clock)

    assert retried.outcome == "succeeded" and core.calls == ["rebuild", "rebuild"]
    assert _requests(project) == []
    assert read_status(project.layout).full_sync == TrackState("succeeded", 0, None, None, None, ())


def test_a_run_limited_to_some_sources_does_not_consume_a_request_for_everything(project, spawner, clock):
    _build(project)
    everything = create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)

    result = run_writer(project.load(), RunRequest("manual_reconcile", sources=("approved-memory",)), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded"
    assert [path.name for path in project.layout.requests_pending_dir.iterdir()] == [f"{everything.request_id}.yaml"]
    assert result.launch == "spawned"


def test_a_rebuild_request_is_not_consumed_by_a_manual_reconcile(project, spawner, clock):
    _build(project)
    rebuild = create_request(project.layout, operation="rebuild", scope="all", sources=(), reasons=("manual",), clock=clock)

    run_writer(project.load(), RunRequest("manual_reconcile"), spawner=spawner, clock=clock)

    assert [path.name for path in project.layout.requests_pending_dir.iterdir()] == [f"{rebuild.request_id}.yaml"]
