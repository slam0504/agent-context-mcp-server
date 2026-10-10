"""`reconcile --source` is checked against the current configuration before anything is
published, so a typo never leaves a request behind. A stored source-scoped request can still
outlive its sources (they vanish between the check and the run, or the request waits out a
missing, older or unusable index, a busy lock, a hand-over to a worker): whoever runs it drops
the unknown ids, reconciles the known ones and deletes the request. Nothing retries for ever,
whatever the index state and whichever process executes it."""
import pytest

from agent_context.runtime import coordinator
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.pending import create_request
from agent_context.runtime.status import read_status
from agent_context.store import schema, sync
from agent_context.store.lock import WriterLock


def _run(project, spawner, clock, **kwargs):
    return run_writer(project.load(), RunRequest("manual_reconcile", **kwargs), spawner=spawner, clock=clock)


def _worker(project, spawner, clock, **kwargs):
    return run_writer(project.load(), RunRequest("worker", **kwargs), spawner=spawner, clock=clock)


def _log(project):
    path = project.layout.logs_dir / "worker.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _stale_request(project, clock, *sources):
    project.layout.ensure_dirs()
    return create_request(
        project.layout, operation="reconcile", scope="sources", sources=sources or ("ghost",), reasons=("manual",), clock=clock,
    )


@pytest.fixture
def ghost_passes_the_check(monkeypatch):
    """The check sees `ghost` (discovery found it a moment ago); every run's own plan does not."""
    monkeypatch.setattr(coordinator, "_known_source_ids", lambda config: frozenset({"approved-memory", "ghost"}))


def _pending(project):
    directory = project.layout.requests_pending_dir
    return sorted(path.name for path in directory.iterdir()) if directory.exists() else []


@pytest.fixture
def forbid_cores(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("an unknown source must be refused before any core runs")

    for name in ("rebuild_locked", "reconcile_locked", "index_marker_paths_locked"):
        monkeypatch.setattr(coordinator, name, forbidden)


@pytest.mark.parametrize("index", ["missing", "ok"])
def test_an_unknown_source_is_refused_before_a_request_is_published(project, spawner, clock, forbid_cores, index):
    project.write_doc("a.md")
    if index == "ok":
        assert sync.rebuild(project.load()).outcome == "succeeded"
        project.layout.ensure_dirs()

    result = _run(project, spawner, clock, sources=("nope", "approved-memory"))

    assert (result.outcome, result.reason_code) == ("failed", "config_error")
    assert "nope" in result.message and "approved-memory" not in result.message
    assert result.full_sync is None and result.launch is None and spawner.calls == []
    assert _pending(project) == []
    assert not project.layout.status.exists()
    assert (project.db_path.exists()) == (index == "ok")


def test_a_known_source_is_still_accepted_without_an_index_but_waits_for_the_first_build(project, spawner, clock):
    project.write_doc("a.md")

    result = _run(project, spawner, clock, sources=("approved-memory",))

    assert (result.outcome, result.reason_code) == ("deferred", "no_index")
    assert len(_pending(project)) == 1


def test_a_source_that_vanishes_between_the_check_and_the_run_leaves_no_request(project, spawner, clock, monkeypatch):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    bystanders = [
        create_request(project.layout, operation="reconcile", scope="sources", sources=("approved-memory",), reasons=("x",), clock=clock),
        create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("y",), clock=clock),
        create_request(project.layout, operation="rebuild", scope="all", sources=(), reasons=("z",), clock=clock),
    ]
    # The check sees "ghost" (discovery found it a moment ago); the run's own plan does not.
    monkeypatch.setattr(coordinator, "_known_source_ids", lambda config: frozenset({"approved-memory", "ghost"}))

    result = _run(project, spawner, clock, sources=("ghost",))

    assert (result.outcome, result.reason_code) == ("failed", "config_error")
    assert result.full_sync.reason_code == "config_error" and result.full_sync.skipped_sources == ("ghost",)
    assert _pending(project) == sorted(f"{request.request_id}.yaml" for request in bystanders), "only unrelated requests are left"
    assert list(project.layout.processing_dir.iterdir()) == []
    assert read_status(project.layout).full_sync.consecutive_failures == 1


def test_a_real_core_failure_still_puts_every_request_back(project, spawner, clock, monkeypatch, run_result):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    elder = create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    monkeypatch.setattr(
        coordinator, "reconcile_locked", lambda config, lease, *, sources=None: run_result("failed", "config_error", clean=False),
    )

    result = run_writer(project.load(), RunRequest("worker"), spawner=spawner, clock=clock)

    assert (result.outcome, result.reason_code) == ("failed", "config_error")
    assert _pending(project) == [f"{elder.request_id}.yaml"]


def test_a_manual_run_with_one_vanished_and_one_valid_source_reconciles_the_valid_one_and_still_reports_the_typo(
    project, spawner, clock, ghost_passes_the_check,
):
    project.write_doc("a.md", "Old.\n")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    project.write_doc("a.md", "New.\n")

    result = _run(project, spawner, clock, sources=("approved-memory", "ghost"))

    assert (result.outcome, result.reason_code) == ("failed", "config_error")
    assert "ghost" in result.message and "approved-memory" not in result.message
    assert result.full_sync.documents_written == 1, "the valid source was reconciled"
    assert _pending(project) == [] and list(project.layout.processing_dir.iterdir()) == []
    assert read_status(project.layout).full_sync.consecutive_failures == 1
    assert "ghost" in _log(project)


def test_a_stale_request_left_by_a_deferred_manual_run_is_consumed_by_the_first_build(
    project, spawner, clock, ghost_passes_the_check,
):
    project.write_doc("a.md")

    manual = _run(project, spawner, clock, sources=("ghost",))

    assert (manual.outcome, manual.reason_code) == ("deferred", "no_index")
    assert len(_pending(project)) == 1

    worker = _worker(project, spawner, clock)

    assert worker.outcome == "succeeded"
    assert worker.full_sync.skipped_sources == ("ghost",) and "ghost" in _log(project)
    assert project.db_path.exists() and _pending(project) == []
    assert list(project.layout.processing_dir.iterdir()) == []


def test_a_stale_request_left_by_a_deferred_manual_run_is_consumed_by_the_upgrade_rebuild(
    project, spawner, clock, make_db, ghost_passes_the_check,
):
    project.write_doc("a.md")
    make_db(project.db_path, schema_version=0)

    manual = _run(project, spawner, clock, sources=("ghost",))

    assert (manual.outcome, manual.reason_code) == ("deferred", "schema_mismatch")
    assert len(_pending(project)) == 1

    worker = _worker(project, spawner, clock)

    assert worker.outcome == "succeeded" and _pending(project) == []
    assert worker.full_sync.skipped_sources == ("ghost",) and "ghost" in _log(project)
    conn = schema.open_reader(project.db_path)
    try:
        assert schema.read_meta(conn)["schema_version"] == schema.SCHEMA_VERSION
    finally:
        conn.close()


def test_a_stale_request_waiting_out_an_unusable_index_is_dropped_once_the_index_is_repaired(
    project, spawner, clock, make_db,
):
    project.write_doc("a.md")
    make_db(project.db_path, schema_version=schema.SCHEMA_VERSION + 1)
    _stale_request(project, clock)

    blocked = _worker(project, spawner, clock)

    assert (blocked.outcome, blocked.reason_code) == ("deferred", "schema_newer")
    assert len(_pending(project)) == 1

    project.db_path.unlink()
    assert sync.rebuild(project.load()).outcome == "succeeded"
    clock.advance(31)
    repaired = _worker(project, spawner, clock)

    assert repaired.outcome == "succeeded"
    assert repaired.full_sync.skipped_sources == ("ghost",)
    assert _pending(project) == [] and list(project.layout.processing_dir.iterdir()) == []
    assert "ghost" in _log(project)
    assert spawner.calls == []


def test_a_stale_request_handed_to_a_worker_by_a_busy_lock_is_dropped_by_that_worker(
    project, spawner, clock, ghost_passes_the_check,
):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()

    with WriterLock(project.layout.writer_lock):
        busy = _run(project, spawner, clock, sources=("ghost",))

    assert (busy.outcome, busy.reason_code, busy.launch) == ("deferred", "lock_busy", "spawned")
    assert len(_pending(project)) == 1

    worker = _worker(project, spawner, clock, token_id=spawner.calls[0])

    assert worker.outcome == "succeeded" and worker.full_sync.skipped_sources == ("ghost",)
    assert _pending(project) == []
    assert "ghost" in _log(project)


def test_one_stale_request_does_not_poison_a_valid_one_merged_with_it(project, spawner, clock):
    project.write_doc("a.md", "Old.\n")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    project.write_doc("a.md", "New.\n")
    _stale_request(project, clock, "ghost", "also-gone")
    valid = _stale_request(project, clock, "approved-memory")
    assert len(_pending(project)) == 2

    result = _worker(project, spawner, clock)

    assert (result.outcome, result.reason_code) == ("succeeded", None)
    assert result.full_sync.documents_written == 1, "the valid request's source was reconciled"
    assert result.full_sync.skipped_sources == ("also-gone", "ghost")
    assert _pending(project) == [] and list(project.layout.processing_dir.iterdir()) == []
    assert "also-gone" in _log(project) and "ghost" in _log(project)
    assert valid.request_id not in "".join(path.name for path in project.layout.requests_pending_dir.iterdir())


def test_a_stale_request_is_put_back_only_when_a_known_source_really_fails(project, spawner, clock, monkeypatch, run_result):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    _stale_request(project, clock, "ghost", "approved-memory")
    monkeypatch.setattr(
        coordinator, "reconcile_locked",
        lambda config, lease, *, sources=None, skip_unknown_sources=False: run_result(
            "partial", None, clean=False, failed_sources=("approved-memory",),
        ),
    )

    result = _worker(project, spawner, clock)

    assert result.outcome == "partial"
    assert len(_pending(project)) == 1, "the failure is real, so the request waits for the retry"


def _count_plan_runs(monkeypatch):
    calls = {"check": 0, "core": 0}
    real_check, real_core = coordinator.plan_run, sync.plan_run

    def counting(name, real):
        def wrapper(config):
            calls[name] += 1
            return real(config)

        return wrapper

    monkeypatch.setattr(coordinator, "plan_run", counting("check", real_check))
    monkeypatch.setattr(sync, "plan_run", counting("core", real_core))
    return calls


def test_a_worker_dropping_a_stale_request_plans_once_and_never_validates(project, spawner, clock, monkeypatch):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    _stale_request(project, clock)
    calls = _count_plan_runs(monkeypatch)

    worker = _worker(project, spawner, clock)

    assert worker.outcome == "succeeded"
    assert calls == {"check": 0, "core": 1}


def test_a_manual_source_run_costs_exactly_the_one_known_extra_plan_run(project, spawner, clock, monkeypatch):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    calls = _count_plan_runs(monkeypatch)

    result = _run(project, spawner, clock, sources=("approved-memory",))

    assert result.outcome == "succeeded"
    assert calls == {"check": 1, "core": 1}


def test_a_full_scope_reconcile_that_satisfies_a_stale_request_reports_and_logs_the_ids(project, spawner, clock):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    _stale_request(project, clock, "ghost")

    result = _worker(project, spawner, clock)

    assert result.outcome == "succeeded" and result.full_sync.skipped_sources == ("ghost",)
    assert _pending(project) == [] and "ghost" in _log(project)


def test_a_manual_full_reconcile_that_satisfies_someone_elses_stale_request_is_not_an_error(project, spawner, clock):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    _stale_request(project, clock, "ghost")

    result = run_writer(project.load(), RunRequest("manual_reconcile"), spawner=spawner, clock=clock)

    assert (result.outcome, result.reason_code) == ("succeeded", None)
    assert result.full_sync.skipped_sources == ("ghost",) and _pending(project) == []
