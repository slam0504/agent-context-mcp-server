"""doctor is a reader (C19, spec 6.7): it never takes the writer lock or the wake guard, never
creates or changes a state file, and touches the database only the way every reader does.
Everything here compares directory snapshots (names, SHA-256, mtime) before and after."""
import fcntl
import sqlite3
from dataclasses import replace
from datetime import timedelta

import pytest

from agent_context.config.models import DiscoveredSource, ScanRoot, SourceKindPolicy
from agent_context.metadata.enums import Authority, RetrievalPolicy, Scope
from agent_context.runtime.doctor import collect, render_json, render_text
from agent_context.runtime.pending import create_request, new_marker, write_marker
from agent_context.runtime.statefiles import format_utc
from agent_context.runtime.status import StatusFile, TrackState, write_status
from agent_context.runtime.wake import try_launch
from agent_context.store import sync
from agent_context.store.lock import WriterLock

SIDECARS = {"index.db-wal", "index.db-shm"}


def _assert_only_sidecars_differ(before, after):
    """Every earlier entry still exists and, sidecars aside, is byte- and mtime-identical; the only new
    entries are the database's own -wal/-shm (SQLite manages those, and may touch ones that exist)."""
    assert set(before) <= set(after)
    assert {name: after[name] for name in before if name not in SIDECARS} == {
        name: value for name, value in before.items() if name not in SIDECARS
    }
    assert set(after) - set(before) <= SIDECARS


def _run(config, clock):
    report = collect(config, clock=clock)
    render_text(report)
    render_json(report)
    return report


def _with_db_at(project, db_path):
    base = project.load()
    return replace(base, local=replace(base.local, db_path=db_path))


def _populate_state(project, clock, scenario):
    """Protocol files in every shape doctor reads: status, markers, requests, a token, a log."""
    layout = project.layout
    layout.ensure_dirs()
    if scenario == "idle":
        write_status(layout, replace(StatusFile.initial(), status_generation=3))
    elif scenario == "damaged":
        layout.status.write_text("{broken", encoding="utf-8")
        (layout.dirty_dir / f"{'a' * 64}.json").write_text("{", encoding="utf-8")
        (layout.requests_pending_dir / "20261008T000000000000Z-0123456789abcdef.yaml").write_text(": [", encoding="utf-8")
        layout.wake_token.write_text("{broken", encoding="utf-8")
    else:
        failing = TrackState("failed", 3, clock.now() + timedelta(seconds=90), "transaction_failed", "boom", ("src-a",))
        write_status(layout, replace(StatusFile.initial(), status_generation=9, full_sync=failing))
        write_marker(layout, new_marker(project.canonical("a.md"), reason="test", tool=None, clock=clock))
        create_request(layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
        layout.wake_token.write_text(
            '{"cooldown": true, "created_at": "%s", "owner_pid": 1, "token_id": "t"}' % format_utc(clock.now()),
            encoding="utf-8",
        )
        (layout.logs_dir / "worker.log").write_text("t pid=1 wake cooldown of 60s installed\n", encoding="utf-8")


SCENARIOS = ["idle", "damaged", "busy"]


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_a_database_outside_the_state_dir_leaves_the_whole_state_dir_exactly_as_it_was(
    project, clock, make_db, dir_snapshot, tmp_path, scenario,
):
    db_path = make_db(tmp_path / "db" / "index.db", last_clean_generation=1)
    config = _with_db_at(project, db_path)
    _populate_state(project, clock, scenario)
    before_state, before_db = dir_snapshot(project.state_dir), dir_snapshot(db_path.parent)

    _run(config, clock)
    _run(config, clock)

    assert dir_snapshot(project.state_dir) == before_state
    _assert_only_sidecars_differ(before_db, dir_snapshot(db_path.parent))


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_a_database_inside_the_state_dir_changes_only_its_own_sidecars(
    project, clock, make_db, dir_snapshot, scenario,
):
    make_db(project.db_path, last_clean_generation=1)
    _populate_state(project, clock, scenario)
    before = dir_snapshot(project.state_dir)

    _run(project.load(), clock)
    _run(project.load(), clock)

    _assert_only_sidecars_differ(before, dir_snapshot(project.state_dir))
    assert not (project.state_dir / "writer.lock").exists() and not (project.state_dir / "wake.lock").exists()


def test_no_lock_file_is_created_and_no_log_line_is_written(project, clock, make_db, dir_snapshot):
    make_db(project.db_path, last_clean_generation=1)
    project.layout.ensure_dirs()
    logs_before = dir_snapshot(project.layout.logs_dir)

    _run(project.load(), clock)

    assert dir_snapshot(project.layout.logs_dir) == logs_before == {}
    assert {path.name for path in project.state_dir.iterdir() if path.is_file()} <= {"index.db"} | SIDECARS


def test_a_missing_state_dir_is_not_created_by_any_report(project, clock, tmp_path):
    before = sorted(path.name for path in tmp_path.iterdir())

    report = _run(project.load(), clock)

    assert report.state == "unavailable" and report.reason == "no_index"
    assert not project.state_dir.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == before


def test_a_missing_database_directory_outside_the_state_dir_is_not_created_either(project, clock, tmp_path):
    config = _with_db_at(project, tmp_path / "not-yet" / "db" / "index.db")

    report = _run(config, clock)

    assert report.db_state == "missing"
    assert not (tmp_path / "not-yet").exists() and not project.state_dir.exists()


def _foreign_sqlite(path):
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE unrelated (x INTEGER)")
    conn.commit()
    conn.close()


@pytest.mark.parametrize("kind", ["foreign_sqlite", "garbage", "truncated", "non_wal"])
def test_a_database_that_may_not_be_ours_leaves_not_a_single_byte_or_file_behind(project, clock, make_db, dir_snapshot, kind):
    project.db_path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "foreign_sqlite":
        _foreign_sqlite(project.db_path)
    elif kind == "garbage":
        project.db_path.write_bytes(b"this is not an sqlite database" * 20)
    elif kind == "truncated":
        make_db(project.db_path)
        project.db_path.write_bytes(project.db_path.read_bytes()[:100])
    else:
        make_db(project.db_path, journal_mode="DELETE")
    for stray in (project.db_path.with_name("index.db-wal"), project.db_path.with_name("index.db-shm")):
        stray.unlink(missing_ok=True)
    _populate_state(project, clock, "idle")
    before = dir_snapshot(project.state_dir)

    report = _run(project.load(), clock)

    assert report.db_state == "unrecognized"
    assert dir_snapshot(project.state_dir) == before


def test_discovery_and_the_manifest_read_do_not_write_the_database(project, gitutil, clock, tmp_path, dir_snapshot):
    policy = SourceKindPolicy(
        source_kind="superpowers_docs", authority_ceiling=Authority.ARTIFACT, default_authority=Authority.ARTIFACT,
        default_scope=Scope.PROJECT, default_policy=RetrievalPolicy.MANUAL_ONLY,
        include_globs=("docs/superpowers/plans/*.md",), exclude_globs=(), status_map={}, max_file_bytes=1_000_000,
        chunked=False,
    )
    base = project.load()
    config = replace(
        base, policies={**base.policies, "superpowers_docs": policy},
        local=replace(
            base.local, scan_roots=(ScanRoot("scan", tmp_path / "scan", 5, (), False),),
            discovered_sources=(DiscoveredSource(kind="superpowers_docs", scan_root_id="scan"),),
        ),
    )
    gitutil.init_repo(tmp_path / "scan" / "repo-a")
    project.write_doc("a.md")
    assert sync.rebuild(config).outcome == "succeeded"
    gitutil.init_repo(tmp_path / "scan" / "repo-b")
    before = dir_snapshot(project.state_dir)

    report = _run(config, clock)

    assert len(report.discovery.new) == 1 and report.discovery.observed_repos == 2
    _assert_only_sidecars_differ(before, dir_snapshot(project.state_dir))


# --- locks ---------------------------------------------------------------------------------------------

def _forbid_flock(monkeypatch):
    def flock(*args, **kwargs):
        raise AssertionError("doctor must not take any lock")

    monkeypatch.setattr(fcntl, "flock", flock)


def test_doctor_completes_while_the_writer_lock_and_the_wake_guard_are_held_and_never_asks_for_either(
    project, clock, make_db, monkeypatch, dir_snapshot,
):
    make_db(project.db_path, last_clean_generation=1)
    _populate_state(project, clock, "idle")

    with WriterLock(project.layout.writer_lock), open(project.layout.wake_lock, "a+") as guard:
        fcntl.flock(guard.fileno(), fcntl.LOCK_EX)
        before = dir_snapshot(project.state_dir)
        with monkeypatch.context() as patched:
            _forbid_flock(patched)
            report = _run(project.load(), clock)
        after = dir_snapshot(project.state_dir)

    assert report.state == "clean"
    _assert_only_sidecars_differ(before, after)


def test_doctor_does_not_disturb_a_launcher_or_a_writer_that_runs_around_it(project, clock, make_db, spawner):
    make_db(project.db_path, last_clean_generation=1)
    project.layout.ensure_dirs()
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)

    _run(project.load(), clock)

    assert try_launch(project.layout, project.load().local.wake, spawner, clock=clock) == "spawned"
    with WriterLock(project.layout.writer_lock):
        pass


_HOLD = """
import fcntl
state = Path(sys.argv[1])
held = [open(state / name, "a+") for name in ("writer.lock", "wake.lock")]
for handle in held:
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
signals = Path(sys.argv[2])
touch(signals / "held")
wait_for(signals / "release")
"""


def test_doctor_completes_while_another_process_holds_the_writer_lock_and_the_wake_guard(
    project, clock, make_db, start_child, finish_child, wait_for_file, tmp_path,
):
    make_db(project.db_path, last_clean_generation=1)
    project.layout.ensure_dirs()
    signals = tmp_path / "signals"
    signals.mkdir()
    child = start_child(_HOLD, project.state_dir, signals)
    try:
        wait_for_file(signals / "held")

        report = _run(project.load(), clock)

        assert report.state == "clean" and report.wake.state == "none"
    finally:
        (signals / "release").write_text("1")
        finish_child(child)
