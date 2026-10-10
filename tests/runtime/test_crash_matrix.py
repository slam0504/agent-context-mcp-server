"""Real SIGKILLs at the durable boundaries of a launcher and of a writer (C18), then the
recovery path: a wake-up and a worker run must leave nothing pending and an index equal to a
fresh rebuild, with a bounded number of workers started. Kill points are injected by wrapping a
function INSIDE the child; src/ contains no kill hook."""
from dataclasses import replace

import pytest

from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.launch import wake_if_pending
from agent_context.runtime.observe import observe
from agent_context.runtime.pending import create_request, pending_summary
from agent_context.runtime.status import read_status
from agent_context.runtime.wake import read_token
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump

LAUNCH_CHILD = """
config = load_config(Path(sys.argv[1]), Path(sys.argv[2]))
point = sys.argv[3]
from agent_context.runtime import launch, trigger, wake

if point == "after_marker":
    kill_after(launch, "write_marker")
elif point == "after_request":
    kill_after(trigger, "create_request")
elif point == "after_token":
    kill_after(wake, "atomic_write_json")
launch.launch_post_tool_use(
    config, [Path(sys.argv[4])], cwd=Path(sys.argv[5]), tool="Edit", spawner=FileSpawner(sys.argv[6]), clock=FixedClock(),
)
"""

WRITER_CHILD = """
config = load_config(Path(sys.argv[1]), Path(sys.argv[2]))
point = sys.argv[3]
from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer

if point == "after_claim":
    kill_after(coordinator, "claim")
elif point == "after_running_status":
    kill_after(coordinator, "write_status", when=lambda layout, status: status.state == "running")
elif point == "after_core":
    kill_after(coordinator, "reconcile_locked")
elif point == "after_final_status":
    kill_after(coordinator, "write_status", when=lambda layout, status: status.state == "idle")
elif point == "after_dispositions":
    kill_after(coordinator, "apply_dispositions")
run_writer(config, RunRequest("worker"), spawner=lambda token_id: None, clock=FixedClock())
"""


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


def _state_files(project):
    layout = project.layout
    return {
        "dirty": sorted(path.name for path in layout.dirty_dir.iterdir()),
        "requests": sorted(path.name for path in layout.requests_pending_dir.iterdir()),
        "processing": sorted(path.name for path in layout.processing_dir.iterdir()),
    }


def _assert_nothing_pending(project):
    summary = pending_summary(project.layout)
    assert (summary.full_sync_work, summary.incremental_work, summary.processing) == (0, 0, 0)
    assert _state_files(project) == {"dirty": [], "requests": [], "processing": []}


# --- launcher ---------------------------------------------------------------------------------------

LAUNCHER_POINTS = [
    ("missing", "after_marker"), ("missing", "after_request"), ("missing", "after_token"),
    ("ok", "after_marker"), ("ok", "after_token"),
]


@pytest.mark.parametrize(("db", "point"), LAUNCHER_POINTS)
def test_a_launcher_killed_between_two_durable_steps_never_leaves_work_without_an_owner(
    project, spawner, clock, start_child, finish_child, tmp_path, db, point,
):
    project.write_doc("a.md")
    if db == "ok":
        assert sync.rebuild(project.load()).outcome == "succeeded"
        project.write_doc("a.md", "Edited.\n")
    project.layout.ensure_dirs()
    spawn_log = tmp_path / "child-spawns.log"

    proc = start_child(LAUNCH_CHILD, project.config_dir, project.local_config, point, project.approved / "a.md", project.root, spawn_log)
    finish_child(proc, killed=True)

    files = _state_files(project)
    assert len(files["dirty"]) == 1
    assert len(files["requests"]) == (1 if db == "missing" and point != "after_marker" else 0)
    assert (read_token(project.layout) is not None) == (point == "after_token")
    assert not spawn_log.exists()

    config = project.load()
    launched = wake_if_pending(config, spawner=spawner, clock=clock)
    if point == "after_token":
        # The dead launcher's token still says "a worker is coming": bounded by wake.stale_seconds.
        assert launched == "already_pending" and spawner.calls == []
        clock.advance(config.local.wake.stale_seconds + 1)
        launched = wake_if_pending(config, spawner=spawner, clock=clock)
    assert launched == "spawned" and len(spawner.calls) == 1

    result = run_writer(config, RunRequest("worker", token_id=spawner.calls[0]), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded"
    _assert_nothing_pending(project)
    assert _dump(project.db_path) == _reference_dump(project, tmp_path)
    assert len(spawner.calls) == 1 and read_token(project.layout) is None


# --- writer: the three 8.3 rows and the two boundaries around them --------------------------------------

WRITER_POINTS = {
    # point: (status.state right after the kill, files left in processing/, observed at once, observed once the heartbeat is stale)
    "after_claim": (None, 2, ("requested", "reconcile_request"), ("requested", "reconcile_request")),
    "after_running_status": ("running", 2, ("running", None), ("failed", "stale_worker")),
    "after_core": ("running", 2, ("running", None), ("failed", "stale_worker")),
    "after_final_status": ("idle", 2, ("requested", "reconcile_request"), ("requested", "reconcile_request")),
    "after_dispositions": ("idle", 0, ("clean", None), ("clean", None)),
}


@pytest.mark.parametrize("point", list(WRITER_POINTS))
def test_a_writer_killed_at_a_durable_boundary_is_recovered_by_the_next_one(
    project, spawner, clock, put_marker, start_child, finish_child, dir_snapshot, tmp_path, point,
):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    project.write_doc("a.md", "Edited.\n")
    project.write_doc("b.md")
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)
    put_marker(project.layout, project.canonical("b.md"))
    state, processing, observed_now, observed_stale = WRITER_POINTS[point]

    proc = start_child(WRITER_CHILD, project.config_dir, project.local_config, point)
    finish_child(proc, killed=True)

    config = project.load()
    assert len(_state_files(project)["processing"]) == processing
    status = read_status(project.layout)
    assert (status.state if status else None) == state
    if point == "after_final_status":
        # Row 11 of spec 8.3: the result is already in the final status, no running/stale_worker is left.
        assert (status.full_sync.last_result, status.full_sync.consecutive_failures) == ("succeeded", 0)
        assert (status.incremental.last_result, status.incremental.consecutive_failures) == ("succeeded", 0)
    if point == "after_core":
        assert "b.md" in [doc["relative_path"] for doc in _dump(project.db_path)["documents"]]

    def protocol_files():
        return {key: value for key, value in dir_snapshot(project.state_dir).items() if not key.startswith("index.db")}

    before = protocol_files()
    observation = observe(config, project.layout, clock=clock)
    assert (observation.state, observation.reason) == observed_now
    clock.advance(120)
    stale = observe(config, project.layout, clock=clock)
    assert (stale.state, stale.reason) == observed_stale
    assert protocol_files() == before, "a reader must not change any state file"

    launched = wake_if_pending(config, spawner=spawner, clock=clock)
    expect_wake = point != "after_dispositions"
    assert launched == ("spawned" if expect_wake else None)
    token = spawner.calls[0] if expect_wake else None

    result = run_writer(config, RunRequest("worker", token_id=token), spawner=spawner, clock=clock)

    assert result.outcome == "succeeded"
    _assert_nothing_pending(project)
    final = read_status(project.layout)
    assert (final.state, final.full_sync.consecutive_failures, final.incremental.consecutive_failures) == ("idle", 0, 0)
    assert observe(config, project.layout, clock=clock).state == "clean"
    assert _dump(project.db_path) == _reference_dump(project, tmp_path)
    assert len(spawner.calls) <= 1
