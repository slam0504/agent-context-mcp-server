"""Every doctor suggestion that recommends a writer command (rebuild, reconcile, or removing the database by hand and
then rebuilding) checks the same ordered preconditions, and every claim is checked against the real core (codex msg 1314).

The order, first failing wins: the state directory cannot be listed, status.json cannot be read, the current source plan
is known to be incomplete (only for advice that ends in a rebuild), and the full sync is in backoff (which only appends
`--ignore-backoff`). A pending census failure is also the observed state: failed/state_unreadable, in every database
state (spec 6.1)."""
import json
import shutil
import sqlite3
from dataclasses import replace
from datetime import timedelta

import pytest

from agent_context.config.models import DiscoveredSource, ScanRoot, SourceKindPolicy
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.runtime.coordinator import RunRequest, run_writer
from agent_context.runtime.doctor import collect, exit_code, render_json
from agent_context.runtime.pending import create_request
from agent_context.runtime.status import StatusFile, TrackState, write_status
from agent_context.store import schema, sync

SUPERPOWERS = SourceKindPolicy(
    source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
    default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
    include_globs=("docs/superpowers/plans/*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000,
    chunked=False,
)
STATUS_FIRST = (
    "status.json cannot be read because of an I/O or permission error, or because it is not a regular file, so no "
    "writer can run, including a rebuild. Fix status.json first: check the permissions and the filesystem of "
    "{state_dir}, and that the path is a regular file. The advice for the index follows once status.json can be read."
)
PLAN_INCOMPLETE = (
    "The index cannot be built or upgraded while the current source plan is incomplete. Fix the repository, "
    "scan-root, ownership, or configured-source problem; use `agent-context inventory` when the discovery section "
    "does not identify it, then run `agent-context rebuild`."
)
REBUILD_BACKOFF = (
    "Full sync is still in backoff; use `agent-context rebuild --ignore-backoff` to retry before next_retry_after."
)
RECONCILE_BACKOFF = (
    "Full sync is still in backoff; use `agent-context reconcile --ignore-backoff` to run before next_retry_after."
)
STATE_UNREADABLE = (
    "The state directory cannot be read ({error}). Check the permissions and the filesystem of {state_dir}."
)
INDEX_LINE = "db_state is {db_state}: the advice for the index follows once the state directory can be read."
HEADS = {
    "newer": "{db} was written by a newer agent-context and is never downgraded: use the newer version",
    "unrecognized": (
        "Cannot confirm that {db} is an index created by this tool (its schema version cannot be read, or it is "
        "not in WAL journal mode). Nothing is deleted automatically"
    ),
}
OPEN_TAILS = {
    "newer": ", or once you have confirmed the file can go, remove it by hand and run `agent-context rebuild`.",
    "unrecognized": ": once you have confirmed the file can go, remove it by hand and run `agent-context rebuild`.",
}


def _db(project, make_db, db):
    if db == "older":
        make_db(project.db_path, schema_version=schema.SCHEMA_VERSION - 1)
    elif db == "newer":
        make_db(project.db_path, schema_version=schema.SCHEMA_VERSION + 1)
    elif db == "unrecognized":
        make_db(project.db_path, journal_mode="DELETE")
    elif db == "ok":
        project.write_doc("a.md")
        assert sync.rebuild(project.load()).outcome == "succeeded"
    else:
        assert db == "missing"
    project.layout.ensure_dirs()


def _remove_by_hand(project):
    for suffix in ("", "-wal", "-shm", "-journal"):
        path = project.db_path.with_name(project.db_path.name + suffix)
        if path.exists():
            path.unlink()


def _census_error(project):
    shutil.rmtree(project.layout.dirty_dir)
    project.layout.dirty_dir.write_text("not a directory", encoding="utf-8")


def _backoff(project, clock, *, result="failed", seconds=30, **fields):
    track = TrackState(result, 1, clock.now() + timedelta(seconds=seconds), "transaction_failed", None, ())
    write_status(project.layout, replace(StatusFile.initial(), full_sync=track, **fields))


def _unclean_plan(project, gitutil, tmp_path):
    """A repo Git rejects under a scan root no source uses: the plan is incomplete, so every rebuild is refused."""
    repo = tmp_path / "scan" / "repo-a"
    gitutil.init_repo(repo)
    (repo / "docs" / "superpowers" / "plans").mkdir(parents=True)
    (repo / "docs" / "superpowers" / "plans" / "p.md").write_text("---\nname: p\n---\nA plan.\n", encoding="utf-8")
    (repo / ".git" / "HEAD").write_text("garbage\n", encoding="utf-8")
    base = project.load()
    scan = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    return replace(
        base, policies={**base.policies, "superpowers_docs": SUPERPOWERS}, local=replace(base.local, scan_roots=(scan,)),
    )


def _run(config, spawner, clock, kind, *, ignore_backoff=False):
    result = run_writer(config, RunRequest(kind, ignore_backoff=ignore_backoff), spawner=spawner, clock=clock)
    return result.outcome, result.reason_code


# --- schema_newer and unrecognized: removing the database is only advised when the rebuild afterwards can work --------

def _open(db, project):
    return (HEADS[db] + OPEN_TAILS[db]).format(db=project.db_path)


def _blocked(db, project, blocker):
    return f"{HEADS[db].format(db=project.db_path)}. {blocker}"


@pytest.mark.parametrize("db", ["newer", "unrecognized"])
def test_the_removal_is_advised_only_when_all_clear_and_then_the_real_rebuild_works(project, clock, spawner, make_db, db):
    project.write_doc("a.md")
    _db(project, make_db, db)

    report = collect(project.load(), clock=clock)

    assert (report.state, report.db_state) == ("unavailable", db)
    assert report.suggestions[0] == _open(db, project)
    _remove_by_hand(project)
    assert _run(project.load(), spawner, clock, "manual_rebuild") == ("succeeded", None)


@pytest.mark.parametrize("db", ["newer", "unrecognized"])
def test_an_unreadable_status_comes_before_the_removal_and_every_real_command_fails(project, clock, spawner, make_db, db):
    project.write_doc("a.md")
    _db(project, make_db, db)
    project.layout.status.mkdir()
    config = project.load()

    report = collect(config, clock=clock)

    assert report.status.file == "unreadable"
    assert report.suggestions[0] == _blocked(db, project, STATUS_FIRST.format(state_dir=project.state_dir))
    assert not any("remove it by hand" in item for item in report.suggestions)
    assert _run(config, spawner, clock, "manual_rebuild") == ("failed", "state_io_failed")
    _remove_by_hand(project)
    assert _run(config, spawner, clock, "manual_rebuild") == ("failed", "state_io_failed")


@pytest.mark.parametrize("db", ["newer", "unrecognized"])
def test_an_incomplete_plan_comes_before_the_removal_and_the_first_build_after_it_is_refused(
    project, gitutil, tmp_path, clock, spawner, make_db, db,
):
    project.write_doc("a.md")
    _db(project, make_db, db)
    config = _unclean_plan(project, gitutil, tmp_path)

    report = collect(config, clock=clock)

    assert report.suggestions[0] == _blocked(db, project, PLAN_INCOMPLETE)
    _remove_by_hand(project)
    assert _run(config, spawner, clock, "manual_rebuild") == ("failed", "incomplete_run")
    assert not project.db_path.exists()


@pytest.mark.parametrize("db", ["newer", "unrecognized"])
def test_backoff_only_appends_to_the_removal_advice_and_the_real_rebuild_after_it_is_deferred(
    project, clock, spawner, make_db, db,
):
    project.write_doc("a.md")
    _db(project, make_db, db)
    _backoff(project, clock)
    config = project.load()

    report = collect(config, clock=clock)

    assert report.suggestions[0] == f"{_open(db, project)} {REBUILD_BACKOFF}"
    _remove_by_hand(project)
    assert _run(config, spawner, clock, "manual_rebuild") == ("deferred", "backoff")
    assert _run(config, spawner, clock, "manual_rebuild", ignore_backoff=True) == ("succeeded", None)


@pytest.mark.parametrize("db", ["newer", "unrecognized"])
def test_the_chain_stops_at_the_first_failing_precondition_and_backoff_never_replaces(
    project, gitutil, tmp_path, clock, make_db, db,
):
    project.write_doc("a.md")
    _db(project, make_db, db)
    config = _unclean_plan(project, gitutil, tmp_path)
    _backoff(project, clock)

    both = collect(config, clock=clock)
    assert both.suggestions[0] == f"{_blocked(db, project, PLAN_INCOMPLETE)} {REBUILD_BACKOFF}"

    project.layout.status.unlink()
    project.layout.status.mkdir()
    all_three = collect(config, clock=clock)
    assert all_three.suggestions[0] == _blocked(db, project, STATUS_FIRST.format(state_dir=project.state_dir))


# --- a state directory that cannot be listed is the observed state, whatever the database is ------------------------

@pytest.mark.parametrize("db", ["missing", "older", "newer", "unrecognized", "ok"])
def test_a_pending_census_failure_is_failed_state_unreadable_in_every_database_state_and_nothing_is_advised(
    project, clock, spawner, make_db, db,
):
    _db(project, make_db, db)
    _census_error(project)
    config = project.load()

    report = collect(config, clock=clock)

    assert (report.state, report.reason, report.db_state) == ("failed", "state_unreadable", "ok" if db == "ok" else db)
    assert report.pending is None and report.pending_error is not None and exit_code(report) == 1
    advice = STATE_UNREADABLE.format(error=report.pending_error, state_dir=project.state_dir)
    expected = [advice] if db == "ok" else [advice, INDEX_LINE.format(db_state=db)]
    assert list(report.suggestions) == expected
    assert not any(word in item for item in report.suggestions for word in ("agent-context rebuild", "reconcile", "by hand"))
    data = json.loads(render_json(report))
    assert (data["state"], data["reason"], data["exit_code"], data["pending_error"]) == (
        "failed", "state_unreadable", 1, report.pending_error,
    )
    # The core agrees: every writer command fails the same way, whatever the database.
    for kind in ("manual_rebuild", "manual_reconcile"):
        assert _run(config, spawner, clock, kind, ignore_backoff=True) == ("failed", "state_io_failed")


def test_the_state_directory_outranks_an_unreadable_status_when_both_are_broken(project, clock, make_db):
    _db(project, make_db, "newer")
    project.layout.status.mkdir()
    _census_error(project)

    report = collect(project.load(), clock=clock)

    assert (report.state, report.reason, report.status.file) == ("failed", "state_unreadable", "unreadable")
    assert report.suggestions[0].startswith("The state directory cannot be read")


# --- reconcile advice and a full sync in backoff ---------------------------------------------------------------------

def _stale(clock):
    return {
        "run_id": "r1", "state": "running", "operation": "reconcile", "started_at": clock.now() - timedelta(seconds=300),
        "heartbeat_at": clock.now() - timedelta(seconds=120), "status_generation": 7,
    }


def _requested(project, clock):
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)


def _never_reconciled(project, clock):
    conn = sqlite3.connect(project.db_path)
    conn.execute("UPDATE meta SET last_clean_generation = NULL")
    conn.commit()
    conn.close()


@pytest.mark.parametrize("backoff", [True, False], ids=["in_backoff", "due"])
@pytest.mark.parametrize(
    ("scenario", "reason"),
    [("stale_worker", "stale_worker"), ("requested", "reconcile_request"), ("never_reconciled", "never_reconciled")],
)
def test_a_reconcile_advice_says_to_ignore_the_backoff_exactly_when_the_real_reconcile_is_deferred(
    project, clock, spawner, make_db, scenario, reason, backoff,
):
    _db(project, make_db, "ok")
    seconds = 30 if backoff else -1
    if scenario == "stale_worker":
        _backoff(project, clock, seconds=seconds, **_stale(clock))
    else:
        _backoff(project, clock, result="succeeded", seconds=seconds)
        (_requested if scenario == "requested" else _never_reconciled)(project, clock)
    config = project.load()

    waiting = collect(config, clock=clock)

    assert (waiting.state, waiting.reason) == ("failed" if scenario == "stale_worker" else "requested", reason)
    assert waiting.suggestions[0].endswith(RECONCILE_BACKOFF) == backoff
    if backoff:
        assert _run(config, spawner, clock, "manual_reconcile") == ("deferred", "backoff")
    assert _run(config, spawner, clock, "manual_reconcile", ignore_backoff=True) == ("succeeded", None)


# --- the discovery-changes line recommends reconcile, so it follows the same chain -------------------------------------

CHANGES = "Discovery found changes: `agent-context reconcile` applies them."
CHANGES_BLOCKED = "Discovery found changes (listed above); they can be applied once the problem above is fixed."


@pytest.fixture
def changed(project, gitutil, tmp_path):
    """An index built over one repo, then a second repo appears: discovery reports a change."""
    base = project.load()
    scan = ScanRoot(scan_root_id="scan", path=tmp_path / "scan", max_depth=5, exclude_dirs=(), follow_symlinks=False)
    config = replace(
        base,
        policies={**base.policies, "superpowers_docs": SUPERPOWERS},
        local=replace(
            base.local, scan_roots=(scan,), discovered_sources=(DiscoveredSource(kind="superpowers_docs", scan_root_id="scan"),),
        ),
    )
    for name in ("repo-a", "repo-b"):
        repo = tmp_path / "scan" / name
        gitutil.init_repo(repo)
        (repo / "docs" / "superpowers" / "plans").mkdir(parents=True)
        (repo / "docs" / "superpowers" / "plans" / "p.md").write_text("---\nname: p\n---\nA plan.\n", encoding="utf-8")
    shutil.rmtree(tmp_path / "scan" / "repo-b")
    project.write_doc("a.md")
    assert sync.rebuild(config).outcome == "succeeded"
    project.layout.ensure_dirs()
    gitutil.init_repo(tmp_path / "scan" / "repo-b")
    return config


def _changes_line(report):
    return [item for item in report.suggestions if item.startswith("Discovery found changes")]


@pytest.mark.parametrize(
    ("pre", "expected"),
    [("none", CHANGES), ("census", CHANGES_BLOCKED), ("status", CHANGES_BLOCKED), ("backoff", f"{CHANGES} {RECONCILE_BACKOFF}")],
)
def test_the_discovery_changes_line_follows_the_chain(project, clock, spawner, changed, pre, expected):
    if pre == "census":
        _census_error(project)
    elif pre == "status":
        project.layout.status.mkdir()
    elif pre == "backoff":
        _backoff(project, clock, result="succeeded")

    report = collect(changed, clock=clock)

    assert len(report.discovery.new) == 1 and _changes_line(report) == [expected]
    outcome = _run(changed, spawner, clock, "manual_reconcile")
    assert outcome == {
        "none": ("succeeded", None), "census": ("failed", "state_io_failed"), "status": ("failed", "state_io_failed"),
        "backoff": ("deferred", "backoff"),
    }[pre]
