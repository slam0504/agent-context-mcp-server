"""run_writer against the real sync core on a real (tmp_path) project: claim matrix, backoff,
track bookkeeping, wake re-check and the damaged-file conversions (C5-C8, C10, C12, C16, C21)."""
from dataclasses import replace
from datetime import timedelta

import pytest

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.observe import observe
from agent_context.runtime.pending import create_request, new_marker, write_marker
from agent_context.runtime.status import StatusFile, TrackState, read_status, write_status
from agent_context.runtime.wake import read_token, try_launch
from agent_context.store import schema, sync
from agent_context.store.dump import canonical_dump
from agent_context.store.lock import WriterLock


def _run(project, spawner, clock, kind="worker", **kwargs):
    return run_writer(project.load(), RunRequest(kind, **kwargs), spawner=spawner, clock=clock)


def _build(project, *names):
    for name in names or ("a.md",):
        project.write_doc(name)
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()


def _dump(project):
    conn = schema.open_reader(project.db_path)
    try:
        return canonical_dump(conn)
    finally:
        conn.close()


def _paths(dump):
    return sorted(doc["relative_path"] for doc in dump["documents"])


def _request(project, clock, *, operation="reconcile", scope="all", sources=(), reasons=("session_start",)):
    project.layout.ensure_dirs()
    return create_request(project.layout, operation=operation, scope=scope, sources=sources, reasons=reasons, clock=clock)


def _marker(project, put_marker, name="a.md"):
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical(name))


def _pending_names(project):
    layout = project.layout
    return {
        "dirty": sorted(path.name for path in layout.dirty_dir.iterdir()),
        "requests": sorted(path.name for path in layout.requests_pending_dir.iterdir()),
        "processing": sorted(path.name for path in layout.processing_dir.iterdir()),
    }


def _wait(clock, seconds):
    return TrackState("failed", 1, clock.now() + timedelta(seconds=seconds), "transaction_failed", "boom", ())


def _set_status(project, **fields):
    write_status(project.layout, replace(StatusFile.initial(), **fields))


class CoreSpy:
    """Replaces the three sync cores in the coordinator and counts the calls."""

    def __init__(self, monkeypatch, run_result):
        self.calls: list[str] = []
        self.rebuild_result = None
        self.reconcile_result = None
        self.marker_result = None
        self._run_result = run_result
        real_rebuild, real_reconcile, real_marker = coordinator.rebuild_locked, coordinator.reconcile_locked, coordinator.index_marker_paths_locked

        def rebuild(config, lease):
            self.calls.append("rebuild")
            return self.rebuild_result if self.rebuild_result is not None else real_rebuild(config, lease)

        def reconcile(config, lease, *, sources=None, skip_unknown_sources=False):
            self.calls.append("reconcile" if sources is None else f"reconcile:{','.join(sources)}")
            if self.reconcile_result is not None:
                return self.reconcile_result
            return real_reconcile(config, lease, sources=sources, skip_unknown_sources=skip_unknown_sources)

        def marker(config, lease, paths):
            self.calls.append("marker")
            if self.marker_result is not None:
                return self.marker_result
            return real_marker(config, lease, paths)

        monkeypatch.setattr(coordinator, "rebuild_locked", rebuild)
        monkeypatch.setattr(coordinator, "reconcile_locked", reconcile)
        monkeypatch.setattr(coordinator, "index_marker_paths_locked", marker)


@pytest.fixture
def cores(monkeypatch, run_result):
    return CoreSpy(monkeypatch, run_result)


# --- the basic manual and first-build runs ---------------------------------------------------

def test_manual_rebuild_without_an_index_builds_it_and_records_a_clean_run(project, spawner, clock):
    project.write_doc("a.md")

    result = _run(project, spawner, clock, "manual_rebuild")

    assert (result.outcome, result.reason_code) == ("succeeded", None)
    assert result.full_sync.outcome == "succeeded" and result.incremental is None
    assert result.launch is None and result.status_write_failed is None and result.disposition_failed is False
    assert result.next_retry_after is None
    assert _paths(_dump(project)) == ["a.md"]
    assert _pending_names(project) == {"dirty": [], "requests": [], "processing": []}
    status = read_status(project.layout)
    assert (status.state, status.status_generation, status.operation) == ("idle", 2, "rebuild")
    assert status.full_sync.last_result == "succeeded" and status.full_sync.consecutive_failures == 0
    assert status.incremental == TrackState.initial()
    assert spawner.calls == []


def test_manual_reconcile_without_an_index_is_a_first_build_not_a_deferral(project, spawner, clock, cores):
    project.write_doc("a.md")

    result = _run(project, spawner, clock, "manual_reconcile")

    assert result.outcome == "succeeded"
    assert cores.calls == ["rebuild"]
    assert _paths(_dump(project)) == ["a.md"]


def test_manual_reconcile_on_an_older_index_upgrades_it_through_a_rebuild(project, spawner, clock, cores, make_db):
    project.write_doc("a.md")
    make_db(project.db_path, schema_version=0)

    result = _run(project, spawner, clock, "manual_reconcile")

    assert result.outcome == "succeeded"
    assert cores.calls == ["rebuild"]
    conn = schema.open_reader(project.db_path)
    try:
        assert schema.read_meta(conn)["schema_version"] == schema.SCHEMA_VERSION
    finally:
        conn.close()
    assert _paths(_dump(project)) == ["a.md"]


@pytest.mark.parametrize("db", ["missing", "older"])
def test_a_worker_with_markers_only_and_no_usable_index_synthesizes_the_full_sync(project, spawner, clock, put_marker, cores, make_db, db):
    project.write_doc("a.md")
    if db == "older":
        make_db(project.db_path, schema_version=0)
    _marker(project, put_marker)

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded"
    assert cores.calls == ["rebuild", "marker"]
    assert result.incremental.processed == (("approved-memory", "a.md"),)
    assert _paths(_dump(project)) == ["a.md"]
    assert _pending_names(project) == {"dirty": [], "requests": [], "processing": []}
    assert read_status(project.layout).operation == ("reconcile+index" if db == "missing" else "rebuild+index")


def test_a_failed_synthesized_full_sync_is_charged_and_puts_the_marker_back(project, spawner, clock, put_marker, cores, run_result):
    project.write_doc("a.md")
    _marker(project, put_marker)
    cores.rebuild_result = run_result("failed", "incomplete_run", clean=False, generation=None)

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("failed", "incomplete_run")
    assert cores.calls == ["rebuild"]
    status = read_status(project.layout)
    assert status.full_sync.consecutive_failures == 1
    assert status.full_sync.next_retry_after == clock.now() + timedelta(seconds=30)
    assert status.incremental == TrackState.initial()
    assert _pending_names(project)["dirty"] != []
    assert spawner.calls == []


def test_the_first_build_that_only_has_a_marker_gets_both_stages_in_one_lease(project, spawner, clock, put_marker):
    project.write_doc("a.md")
    project.write_doc("b.md")
    _marker(project, put_marker, "b.md")

    result = _run(project, spawner, clock)

    assert result.full_sync.documents_written == 2
    assert result.incremental.outcome == "succeeded"


# --- the worker's token and the lock hand-over (C12) -------------------------------------------

def test_a_worker_removes_its_own_wake_token_before_anything_else(project, spawner, clock):
    project.layout.ensure_dirs()
    assert try_launch(project.layout, project.load().local.wake, spawner, clock=clock) == "spawned"
    token_id = spawner.calls[0]

    result = _run(project, spawner, clock, token_id=token_id)

    assert result.outcome == "succeeded"
    assert read_token(project.layout) is None


def test_a_worker_that_cannot_get_the_lock_clears_its_token_and_hands_over_pending_work(project, spawner, clock, put_marker):
    _build(project)
    _marker(project, put_marker)
    config = project.load()
    assert try_launch(project.layout, config.local.wake, spawner, clock=clock) == "spawned"
    old_token = spawner.calls[0]

    with WriterLock(project.layout.writer_lock):
        result = _run(project, spawner, clock, token_id=old_token)

    assert (result.outcome, result.reason_code) == ("deferred", "lock_busy")
    assert result.launch == "spawned"
    assert len(spawner.calls) == 2 and spawner.calls[1] != old_token
    assert read_token(project.layout).token_id == spawner.calls[1]
    assert not project.layout.status.exists() or read_status(project.layout).full_sync == TrackState.initial()


def test_a_timed_out_worker_does_not_wake_anyone_when_the_index_is_fatal(project, spawner, clock, put_marker, make_db):
    make_db(project.db_path, schema_version=999)
    _marker(project, put_marker)
    assert try_launch(project.layout, project.load().local.wake, spawner, clock=clock) == "spawned"
    token = spawner.calls[0]

    with WriterLock(project.layout.writer_lock):
        result = _run(project, spawner, clock, token_id=token)

    assert (result.outcome, result.reason_code) == ("deferred", "lock_busy")
    assert result.launch is None and spawner.calls == [token]
    assert read_token(project.layout) is None


def test_a_timed_out_worker_does_not_wake_anyone_while_a_fresh_writer_is_running(project, spawner, clock, put_marker):
    _build(project)
    _marker(project, put_marker)
    write_status(
        project.layout,
        StatusFile("r", "running", "reconcile", clock.now(), clock.now(), 1, TrackState.initial(), TrackState.initial()),
    )

    with WriterLock(project.layout.writer_lock):
        result = _run(project, spawner, clock)

    assert result.outcome == "deferred" and result.launch is None and spawner.calls == []


def test_a_manual_command_that_finds_the_lock_busy_defers_and_keeps_its_request(project, spawner, clock):
    _build(project)

    with WriterLock(project.layout.writer_lock):
        result = _run(project, spawner, clock, "manual_reconcile")

    assert (result.outcome, result.reason_code) == ("deferred", "lock_busy")
    assert len(_pending_names(project)["requests"]) == 1
    assert not project.layout.status.exists()


# --- backoff (C10) -----------------------------------------------------------------------------

def test_a_track_inside_its_backoff_is_not_claimed_while_the_other_one_still_runs(project, spawner, clock, put_marker, cores):
    _build(project)
    _request(project, clock)
    _marker(project, put_marker)
    _set_status(project, full_sync=_wait(clock, 120))

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded" and cores.calls == ["marker"]
    names = _pending_names(project)
    assert len(names["requests"]) == 1 and names["dirty"] == [] and names["processing"] == []
    assert read_status(project.layout).full_sync.consecutive_failures == 1
    assert spawner.calls == []


def test_a_manual_command_inside_the_full_sync_backoff_defers_and_leaves_status_alone(project, spawner, clock, cores):
    _build(project)
    deadline = clock.now() + timedelta(seconds=90)
    _set_status(project, full_sync=TrackState("failed", 2, deadline, "transaction_failed", "boom", ()))
    before = project.layout.status.read_bytes()

    result = _run(project, spawner, clock, "manual_reconcile")

    assert (result.outcome, result.reason_code) == ("deferred", "backoff")
    assert result.next_retry_after == deadline
    assert cores.calls == []
    assert project.layout.status.read_bytes() == before
    assert len(_pending_names(project)["requests"]) == 1
    assert spawner.calls == []


def test_ignore_backoff_runs_both_tracks_inside_one_lease(project, spawner, clock, put_marker, cores):
    _build(project)
    _marker(project, put_marker)
    _set_status(project, full_sync=_wait(clock, 120), incremental=_wait(clock, 120))

    result = _run(project, spawner, clock, "manual_reconcile", ignore_backoff=True)

    assert result.outcome == "succeeded" and cores.calls == ["reconcile", "marker"]
    status = read_status(project.layout)
    assert status.full_sync == TrackState("succeeded", 0, None, None, None, ())
    assert status.incremental == TrackState("succeeded", 0, None, None, None, ())


def test_manual_index_inside_the_incremental_backoff_leaves_the_marker_and_defers(project, spawner, clock, put_marker, cores):
    _build(project)
    _marker(project, put_marker)
    _set_status(project, incremental=_wait(clock, 45))

    result = _run(project, spawner, clock, "manual_index")

    assert (result.outcome, result.reason_code) == ("deferred", "backoff")
    assert result.next_retry_after == clock.now() + timedelta(seconds=45)
    assert cores.calls == []
    assert len(_pending_names(project)["dirty"]) == 1
    assert spawner.calls == []


def test_manual_reconcile_with_a_backed_off_full_sync_but_a_runnable_marker_still_defers(project, spawner, clock, put_marker, cores):
    _build(project)
    _marker(project, put_marker)
    _set_status(project, full_sync=_wait(clock, 120))

    result = _run(project, spawner, clock, "manual_reconcile")

    assert (result.outcome, result.reason_code) == ("deferred", "backoff")
    assert cores.calls == ["marker"]
    assert result.incremental.outcome == "succeeded"


def test_next_retry_after_is_the_earliest_deadline_still_ahead(project, spawner, clock, cores, run_result):
    _build(project)
    _request(project, clock)
    _set_status(project, incremental=_wait(clock, 600))
    cores.reconcile_result = run_result("failed", "transaction_failed", clean=False)

    result = _run(project, spawner, clock)

    assert result.next_retry_after == clock.now() + timedelta(seconds=30)


# --- the wake loop (focus 3) and the re-check ---------------------------------------------------

def test_a_deferred_core_is_charged_once_and_does_not_start_a_wake_loop(project, spawner, clock, cores, run_result):
    _build(project)
    _request(project, clock)
    cores.reconcile_result = run_result("deferred", "schema_mismatch", clean=False, generation=None, message="why")

    first = _run(project, spawner, clock)

    assert (first.outcome, first.reason_code) == ("deferred", "schema_mismatch")
    status = read_status(project.layout)
    assert (status.full_sync.last_result, status.full_sync.consecutive_failures) == ("failed", 1)
    assert status.full_sync.last_reason_code == "schema_mismatch"
    assert status.full_sync.next_retry_after == clock.now() + timedelta(seconds=30)
    assert len(_pending_names(project)["requests"]) == 1
    assert first.launch is None and spawner.calls == []

    second = _run(project, spawner, clock)

    assert (second.outcome, second.reason_code) == ("deferred", "backoff")
    assert cores.calls == ["reconcile"]
    assert read_status(project.layout).full_sync.consecutive_failures == 1
    assert spawner.calls == []

    clock.advance(31)
    third = _run(project, spawner, clock)
    assert third.reason_code == "schema_mismatch"
    assert read_status(project.layout).full_sync.consecutive_failures == 2
    assert read_status(project.layout).full_sync.next_retry_after == clock.now() + timedelta(seconds=60)


def test_work_that_arrives_while_the_core_runs_is_woken_for_exactly_once_after_release(
    project, spawner, clock, monkeypatch, run_result,
):
    _build(project)
    _request(project, clock)

    def reconcile_while_a_hook_writes_a_marker(config, lease, *, sources=None):
        write_marker(project.layout, new_marker(project.canonical("late.md"), reason="late", tool=None, clock=clock))
        return run_result("succeeded")

    monkeypatch.setattr(coordinator, "reconcile_locked", reconcile_while_a_hook_writes_a_marker)

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded"
    assert result.launch == "spawned"
    assert spawner.calls == [read_token(project.layout).token_id]
    assert len(_pending_names(project)["dirty"]) == 1


def test_nothing_left_after_a_run_means_no_wake(project, spawner, clock):
    _build(project)
    _request(project, clock)
    assert _run(project, spawner, clock).launch is None
    assert spawner.calls == []


def test_an_unexpected_exception_in_the_core_is_a_charged_failure_and_the_next_writer_recovers(project, spawner, clock, monkeypatch):
    import threading

    _build(project)
    _request(project, clock)

    def explode(config, lease, *, sources=None):
        raise RuntimeError("bug in the core")

    monkeypatch.setattr(coordinator, "reconcile_locked", explode)
    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("failed", "internal_error")
    assert not [thread for thread in threading.enumerate() if thread.name == coordinator.HEARTBEAT_THREAD_NAME]
    assert read_status(project.layout).state == "idle"
    assert read_status(project.layout).full_sync.consecutive_failures == 1
    assert len(_pending_names(project)["requests"]) == 1 and _pending_names(project)["processing"] == []
    with WriterLock(project.layout.writer_lock):
        pass

    monkeypatch.undo()
    clock.advance(31)
    recovered = _run(project, spawner, clock)
    assert recovered.outcome == "succeeded"
    assert _pending_names(project) == {"dirty": [], "requests": [], "processing": []}
    assert read_status(project.layout).state == "idle"
    assert read_status(project.layout).full_sync.consecutive_failures == 0


# --- C7: what a track keeps --------------------------------------------------------------------

def test_a_partial_scope_success_leaves_an_earlier_full_sync_failure_exactly_as_it_was(project, spawner, clock):
    _build(project)
    failure = TrackState("failed", 3, clock.now() + timedelta(seconds=100), "transaction_failed", "boom", ("x",))
    _set_status(project, full_sync=failure)

    result = _run(project, spawner, clock, "manual_reconcile", sources=("approved-memory",), ignore_backoff=True)

    assert result.outcome == "succeeded"
    assert read_status(project.layout).full_sync == failure
    assert observe(project.load(), project.layout, clock=clock).reason == "full_sync_failed"


def test_a_worker_that_only_finds_a_source_scoped_request_does_not_touch_full_sync(project, spawner, clock, cores):
    _build(project)
    _request(project, clock, scope="sources", sources=("approved-memory",))
    failure = TrackState("failed", 2, clock.now() - timedelta(seconds=1), "transaction_failed", "boom", ())
    _set_status(project, full_sync=failure)

    result = _run(project, spawner, clock)

    assert result.outcome == "succeeded" and cores.calls == ["reconcile:approved-memory"]
    assert read_status(project.layout).full_sync == failure
    assert _pending_names(project)["requests"] == []


def test_a_partial_incremental_run_is_observed_as_incremental_failed_until_one_succeeds(project, spawner, clock, put_marker):
    import shutil

    _build(project)
    _marker(project, put_marker)
    shutil.rmtree(project.approved)

    partial = _run(project, spawner, clock, "manual_index")

    assert partial.outcome == "partial"
    assert read_status(project.layout).incremental.last_result == "partial"
    assert (observe(project.load(), project.layout, clock=clock).state, observe(project.load(), project.layout, clock=clock).reason) == (
        "failed", "incremental_failed",
    )

    project.write_doc("a.md")
    clock.advance(31)
    ok = _run(project, spawner, clock, "manual_index")

    assert ok.outcome == "succeeded"
    assert read_status(project.layout).incremental == TrackState("succeeded", 0, None, None, None, ())
    assert observe(project.load(), project.layout, clock=clock).state == "clean"


def test_a_successful_incremental_run_does_not_clear_a_full_sync_failure(project, spawner, clock, put_marker):
    _build(project)
    _marker(project, put_marker)
    failure = TrackState("failed", 1, clock.now() + timedelta(seconds=600), "transaction_failed", "boom", ())
    _set_status(project, full_sync=failure)

    result = _run(project, spawner, clock, "manual_index")

    assert result.outcome == "succeeded"
    assert read_status(project.layout).full_sync == failure


def test_two_incremental_failures_with_a_success_between_count_from_scratch(project, spawner, clock, put_marker, cores, run_result):
    from agent_context.store.sync import MarkerPathsResult

    _build(project)
    failing = MarkerPathsResult(run_result("failed", "transaction_failed", clean=False), frozenset(), frozenset(), {})

    def failures():
        return read_status(project.layout).incremental.consecutive_failures

    cores.marker_result = failing
    _marker(project, put_marker)
    _run(project, spawner, clock, "manual_index")
    assert failures() == 1

    cores.marker_result = None
    clock.advance(31)
    assert _run(project, spawner, clock, "manual_index").outcome == "succeeded"
    assert failures() == 0

    cores.marker_result = failing
    _marker(project, put_marker)
    _run(project, spawner, clock, "manual_index")
    assert failures() == 1


# --- C16 on real runs ----------------------------------------------------------------------------

def _partial_markers(run_result):
    from agent_context.store.sync import MarkerPathsResult

    return MarkerPathsResult(run_result("partial", None, clean=False, failed_sources=("approved-memory",)), frozenset(), frozenset(), {})


def test_full_sync_succeeded_and_incremental_partial_is_partial(project, spawner, clock, put_marker, cores, run_result):
    _build(project)
    _request(project, clock)
    _marker(project, put_marker)
    cores.marker_result = _partial_markers(run_result)

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("partial", None)
    assert result.full_sync.outcome == "succeeded" and result.incremental.outcome == "partial"
    status = read_status(project.layout)
    assert status.full_sync.last_result == "succeeded" and status.incremental.last_result == "partial"
    assert status.incremental.failed_sources == ("approved-memory",)


def test_full_sync_partial_and_incremental_succeeded_is_partial(project, spawner, clock, put_marker, cores, run_result):
    _build(project)
    _request(project, clock)
    _marker(project, put_marker)
    cores.reconcile_result = run_result("partial", None, clean=False, failed_sources=("approved-memory",))

    result = _run(project, spawner, clock)

    assert result.outcome == "partial" and result.incremental.outcome == "succeeded"
    assert read_status(project.layout).full_sync.consecutive_failures == 1


def test_completed_with_errors_in_one_stage_and_success_in_the_other(project, spawner, clock, put_marker, cores, run_result):
    _build(project)
    _request(project, clock)
    _marker(project, put_marker)
    cores.reconcile_result = run_result("completed_with_errors", None, errors=1)

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("completed_with_errors", None)
    assert read_status(project.layout).full_sync.last_result == "completed_with_errors"
    assert read_status(project.layout).full_sync.consecutive_failures == 0


def test_a_worker_with_both_tracks_backed_off_defers_and_reports_the_earlier_deadline(project, spawner, clock, put_marker, cores):
    _build(project)
    _request(project, clock)
    _marker(project, put_marker)
    _set_status(project, full_sync=_wait(clock, 300), incremental=_wait(clock, 45))

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("deferred", "backoff")
    assert result.next_retry_after == clock.now() + timedelta(seconds=45)
    assert cores.calls == [] and spawner.calls == []
    assert {name: len(files) for name, files in _pending_names(project).items()} == {"dirty": 1, "requests": 1, "processing": 0}


# --- a wake launch that cannot run never turns a finished run into an exception (R2) --------------

def _break_wake_lock(project):
    project.layout.ensure_dirs()
    project.layout.wake_lock.unlink(missing_ok=True)
    project.layout.wake_lock.mkdir()


def test_a_committed_run_reports_its_outcome_when_the_recheck_cannot_launch(project, spawner, clock):
    _build(project)
    _request(project, clock, operation="rebuild")
    _break_wake_lock(project)

    result = _run(project, spawner, clock, "manual_reconcile")

    assert (result.outcome, result.reason_code) == ("succeeded", None)
    assert result.launch is None and spawner.calls == []
    status = read_status(project.layout)
    assert status.state == "idle" and status.full_sync.last_result == "succeeded"
    assert "cannot launch a worker" in (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")


def test_a_busy_lock_defers_even_when_the_hand_over_cannot_launch(project, spawner, clock):
    _build(project)
    _break_wake_lock(project)

    with WriterLock(project.layout.writer_lock):
        result = _run(project, spawner, clock, "manual_reconcile")

    assert (result.outcome, result.reason_code) == ("deferred", "lock_busy")
    assert result.launch is None and spawner.calls == []
    assert "cannot launch a worker" in (project.layout.logs_dir / "worker.log").read_text(encoding="utf-8")


def test_a_marker_survives_a_symlinked_root_that_moves_during_enumeration(project, spawner, clock, put_marker, monkeypatch):
    """The marker's verdict comes from the classification the core ran with; a root that is
    re-pointed while the run is in flight must not turn the marker into a deletable one."""
    import yaml

    from agent_context.ownership.slug import canonical_path

    first, second, link = project.root / "first", project.root / "second", project.root / "link"
    for base, name in ((first, "a.md"), (second, "other.md")):
        (base / "docs").mkdir(parents=True)
        (base / "docs" / name).write_text(f"---\nname: {name}\n---\nBody.\n", encoding="utf-8")
    link.symlink_to(first, target_is_directory=True)
    local = yaml.safe_load(project.local_config.read_text(encoding="utf-8"))
    local["roots"][0]["path"] = str(link / "docs")
    project.local_config.write_text(yaml.safe_dump(local), encoding="utf-8")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    put_marker(project.layout, canonical_path(first / "docs" / "a.md", strict=False))
    real_enumerate = sync.enumerate_source

    def repoint_then_fail(plan):
        link.unlink()
        link.symlink_to(second, target_is_directory=True)
        return replace(real_enumerate(plan), files=(), error="simulated enumeration failure")

    monkeypatch.setattr(sync, "enumerate_source", repoint_then_fail)

    result = _run(project, spawner, clock, "manual_index")

    assert result.outcome == "partial"
    assert len(_pending_names(project)["dirty"]) == 1 and _pending_names(project)["processing"] == []
    assert read_status(project.layout).incremental.last_result == "partial"
