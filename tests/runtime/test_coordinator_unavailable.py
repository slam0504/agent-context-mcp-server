"""An index that cannot be used: manual `index` (C20, branch A) and the fatal-index accounting
of C22 (branch B). The point of every test here is what does NOT happen: no claim, no core,
no heartbeat, no worker."""
from dataclasses import replace
from datetime import timedelta

import pytest
import yaml

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.observe import observe
from agent_context.runtime.pending import create_request
from agent_context.runtime.status import StatusFile, TrackState, read_status, write_status
from agent_context.store import schema, sync


def _run(project, spawner, clock, kind="worker", **kwargs):
    return run_writer(project.load(), RunRequest(kind, **kwargs), spawner=spawner, clock=clock)


@pytest.fixture
def untouchable(monkeypatch):
    """Everything a fatal or non-ok index must never reach."""
    calls: list[str] = []

    def trap(name):
        def forbidden(*args, **kwargs):
            calls.append(name)
            raise AssertionError(f"{name} must not be called")

        return forbidden

    for name in ("claim", "merge_claimed", "decide", "apply_dispositions", "rebuild_locked", "reconcile_locked", "index_marker_paths_locked"):
        monkeypatch.setattr(coordinator, name, trap(name))
    monkeypatch.setattr(coordinator._Heartbeat, "start", trap("heartbeat"))
    return calls


def _db(project, make_db, state):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    if state == "ok":
        assert sync.rebuild(project.load()).outcome == "succeeded"
    elif state == "older":
        make_db(project.db_path, schema_version=0)
    elif state == "newer":
        make_db(project.db_path, schema_version=schema.SCHEMA_VERSION + 1)
    elif state == "unrecognized":
        project.db_path.parent.mkdir(parents=True, exist_ok=True)
        project.db_path.write_bytes(b"this is not an sqlite database\n" * 16)


def _requests(project):
    return [yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted(project.layout.requests_pending_dir.iterdir())]


def _dirty(project):
    return sorted(path.name for path in project.layout.dirty_dir.iterdir())


def _set_status(project, **fields):
    write_status(project.layout, replace(StatusFile.initial(), **fields))


def _failure(clock, count, seconds):
    return TrackState("failed", count, clock.now() + timedelta(seconds=seconds), "transaction_failed", "boom", ())


FATAL = [("newer", "schema_newer"), ("unrecognized", "schema_mismatch")]


# --- C20: manual index on an index that is not ok ------------------------------------------------

def test_manual_index_without_an_index_keeps_the_marker_asks_for_a_first_build_and_wakes_a_worker(
    project, spawner, clock, put_marker, untouchable,
):
    project.write_doc("a.md")
    project.layout.ensure_dirs()
    put_marker(project.layout, project.canonical("a.md"))

    result = _run(project, spawner, clock, "manual_index")

    assert (result.outcome, result.reason_code) == ("deferred", "no_index")
    assert result.launch == "spawned" and len(spawner.calls) == 1
    assert _requests(project) == [
        {"operation": "reconcile", "scope": "all", "sources": [], "reasons": ["no_index"], "created_at": clock.now().isoformat()},
    ]
    assert len(_dirty(project)) == 1
    assert not project.layout.status.exists()
    assert untouchable == []


def test_manual_index_on_an_older_index_asks_for_the_upgrade(project, spawner, clock, put_marker, make_db, untouchable):
    _db(project, make_db, "older")
    put_marker(project.layout, project.canonical("a.md"))

    result = _run(project, spawner, clock, "manual_index")

    assert (result.outcome, result.reason_code) == ("deferred", "schema_mismatch")
    assert result.launch == "spawned"
    [request] = _requests(project)
    assert (request["operation"], request["scope"], request["reasons"]) == ("rebuild", "all", ["schema_mismatch"])
    assert len(_dirty(project)) == 1 and not project.layout.status.exists()


@pytest.mark.parametrize("existing", [("reconcile", "all"), ("rebuild", "all")])
def test_manual_index_does_not_duplicate_a_request_that_already_covers_the_need(project, spawner, clock, put_marker, untouchable, existing):
    project.layout.ensure_dirs()
    project.write_doc("a.md")
    create_request(project.layout, operation=existing[0], scope=existing[1], sources=(), reasons=("session_start",), clock=clock)
    put_marker(project.layout, project.canonical("a.md"))

    _run(project, spawner, clock, "manual_index")

    assert len(_requests(project)) == 1


def test_manual_index_adds_a_reconcile_request_when_only_a_source_scoped_one_exists(project, spawner, clock, put_marker, untouchable):
    project.layout.ensure_dirs()
    project.write_doc("a.md")
    create_request(project.layout, operation="reconcile", scope="sources", sources=("x",), reasons=("manual",), clock=clock)
    put_marker(project.layout, project.canonical("a.md"))

    _run(project, spawner, clock, "manual_index")

    assert len(_requests(project)) == 2


def test_manual_index_on_a_missing_index_inside_the_full_sync_backoff_does_not_wake(project, spawner, clock, put_marker, untouchable):
    project.layout.ensure_dirs()
    project.write_doc("a.md")
    put_marker(project.layout, project.canonical("a.md"))
    _set_status(project, full_sync=_failure(clock, 1, 30))

    result = _run(project, spawner, clock, "manual_index")

    assert result.reason_code == "no_index" and result.launch is None and spawner.calls == []


@pytest.mark.parametrize(("state", "reason"), FATAL)
def test_manual_index_on_a_fatal_index_only_leaves_the_marker(project, spawner, clock, put_marker, make_db, untouchable, state, reason):
    _db(project, make_db, state)
    put_marker(project.layout, project.canonical("a.md"))
    before = project.db_path.read_bytes()

    result = _run(project, spawner, clock, "manual_index")

    assert (result.outcome, result.reason_code) == ("deferred", reason)
    assert result.launch is None and spawner.calls == []
    assert _requests(project) == [] and len(_dirty(project)) == 1
    assert not project.layout.status.exists()
    assert project.db_path.read_bytes() == before
    assert str(project.db_path) in result.message


# --- C22: fatal index accounting ---------------------------------------------------------------

@pytest.mark.parametrize(("state", "reason"), FATAL)
def test_c22_1_manual_rebuild_on_a_fatal_index_that_is_due_is_charged_once_and_fails(project, spawner, clock, put_marker, make_db, untouchable, state, reason):
    _db(project, make_db, state)
    put_marker(project.layout, project.canonical("a.md"))
    before = project.db_path.read_bytes()

    result = _run(project, spawner, clock, "manual_rebuild")

    assert (result.outcome, result.reason_code) == ("failed", reason)
    assert result.launch is None and spawner.calls == [] and untouchable == []
    status = read_status(project.layout)
    assert (status.state, status.status_generation) == ("idle", 2)
    assert (status.full_sync.last_result, status.full_sync.consecutive_failures, status.full_sync.last_reason_code) == ("failed", 1, reason)
    assert status.full_sync.next_retry_after == clock.now() + timedelta(seconds=30)
    assert result.next_retry_after == status.full_sync.next_retry_after
    assert status.incremental == TrackState.initial()
    assert len(_requests(project)) == 1 and len(_dirty(project)) == 1
    assert list(project.layout.processing_dir.iterdir()) == []
    assert project.db_path.read_bytes() == before
    assert observe(project.load(), project.layout, clock=clock).state == "unavailable"


def test_c22_2_manual_reconcile_on_a_fatal_index_inside_the_backoff_is_not_charged_again_but_still_fails(project, spawner, clock, make_db, untouchable):
    _db(project, make_db, "newer")
    _set_status(project, full_sync=_failure(clock, 2, 60), status_generation=5)
    before = project.layout.status.read_bytes()

    result = _run(project, spawner, clock, "manual_reconcile")

    assert (result.outcome, result.reason_code) == ("failed", "schema_newer")
    assert project.layout.status.read_bytes() == before
    assert result.next_retry_after == clock.now() + timedelta(seconds=60)
    assert len(_requests(project)) == 1 and spawner.calls == [] and untouchable == []


def test_c22_3_ignore_backoff_charges_a_fatal_index_even_inside_the_backoff(project, spawner, clock, make_db, untouchable):
    _db(project, make_db, "unrecognized")
    _set_status(project, full_sync=_failure(clock, 2, 60))

    result = _run(project, spawner, clock, "manual_rebuild", ignore_backoff=True)

    assert (result.outcome, result.reason_code) == ("failed", "schema_mismatch")
    status = read_status(project.layout)
    assert status.full_sync.consecutive_failures == 3
    assert status.full_sync.next_retry_after == clock.now() + timedelta(seconds=120)
    assert untouchable == []


@pytest.mark.parametrize(("state", "reason"), FATAL)
def test_c22_4_a_worker_that_finds_the_index_fatal_charges_a_due_pending_request(project, spawner, clock, make_db, untouchable, state, reason):
    _db(project, make_db, "ok")
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)
    project.db_path.unlink()
    _db(project, make_db, state)

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("deferred", reason)
    status = read_status(project.layout)
    assert status.full_sync.consecutive_failures == 1 and status.full_sync.last_reason_code == reason
    assert len(_requests(project)) == 1
    assert result.launch is None and spawner.calls == [] and untouchable == []


def test_a_worker_on_a_fatal_index_with_the_request_inside_the_backoff_is_not_charged_again(project, spawner, clock, make_db, untouchable):
    _db(project, make_db, "newer")
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("session_start",), clock=clock)
    _set_status(project, full_sync=_failure(clock, 1, 30))

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("deferred", "backoff")
    assert read_status(project.layout).full_sync.consecutive_failures == 1
    assert untouchable == []


@pytest.mark.parametrize(("state", "reason"), FATAL)
def test_an_in_flight_worker_that_finds_only_ordinary_markers_does_not_charge_or_write_status(
    project, spawner, clock, put_marker, make_db, untouchable, state, reason,
):
    _db(project, make_db, state)
    put_marker(project.layout, project.canonical("a.md"))

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("deferred", reason)
    assert not project.layout.status.exists()
    assert len(_dirty(project)) == 1 and list(project.layout.processing_dir.iterdir()) == []
    assert result.launch is None and spawner.calls == [] and untouchable == []


@pytest.mark.parametrize(("state", "reason"), FATAL)
def test_a_damaged_marker_is_not_a_request_so_nothing_is_charged_but_the_work_is_still_unavailable(
    project, spawner, clock, make_db, untouchable, state, reason,
):
    _db(project, make_db, state)
    damaged = project.layout.dirty_dir / ("a" * 64 + ".json")
    damaged.write_text("{not a marker", encoding="utf-8")

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("deferred", reason)
    assert not project.layout.status.exists()
    assert damaged.exists() and result.launch is None and spawner.calls == []
    assert untouchable == []


@pytest.mark.parametrize(("state", "reason"), FATAL)
def test_a_file_in_processing_nobody_can_name_is_unavailable_work_too_and_is_not_charged(
    project, spawner, clock, make_db, untouchable, state, reason,
):
    _db(project, make_db, state)
    mystery = project.layout.processing_dir / "left-by-hand.txt"
    mystery.write_text("not a protocol file name", encoding="utf-8")

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("deferred", reason)
    assert not project.layout.status.exists()
    assert mystery.exists() and result.launch is None and spawner.calls == []
    assert untouchable == []


@pytest.mark.parametrize("kind", ["manual_reconcile", "manual_rebuild"])
@pytest.mark.parametrize(("state", "reason"), FATAL)
def test_a_manual_full_sync_on_a_fatal_index_fails_whether_or_not_it_was_charged(
    project, spawner, clock, make_db, untouchable, state, reason, kind,
):
    """C16 R4: it did not do what it was asked and needs a human, so it is not a deferral."""
    _db(project, make_db, state)

    first = _run(project, spawner, clock, kind)
    second = _run(project, spawner, clock, kind)

    assert (first.outcome, first.reason_code) == ("failed", reason)
    assert (second.outcome, second.reason_code) == ("failed", reason)
    assert read_status(project.layout).full_sync.consecutive_failures == 1
    assert untouchable == []


def test_a_worker_on_a_fatal_index_with_nothing_pending_simply_succeeds(project, spawner, clock, make_db, untouchable):
    _db(project, make_db, "newer")

    result = _run(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("succeeded", None)
    assert not project.layout.status.exists() and untouchable == []


def test_the_fatal_message_names_the_file_and_the_manual_way_out(project, spawner, clock, make_db, untouchable):
    _db(project, make_db, "unrecognized")
    create_request(project.layout, operation="rebuild", scope="all", sources=(), reasons=("manual",), clock=clock)

    result = _run(project, spawner, clock, "manual_rebuild")

    assert str(project.db_path) in result.message
    assert "remove" in result.message and "rebuild" in result.message
