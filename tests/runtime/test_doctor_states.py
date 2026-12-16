"""doctor's report per observed state (spec 6.1, 6.7, C14): one JSON snapshot and one exit
code for every state, including the odd ones (a damaged or unreadable status.json, a state
directory that cannot be listed, a missing, older, newer or foreign index)."""
import copy
import errno
import json
import os
import shutil
import sqlite3
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from agent_context.runtime import doctor, status as status_module
from agent_context.runtime.doctor import collect, exit_code, render_json, render_text, to_dict
from agent_context.runtime.pending import create_request, new_marker, write_marker
from agent_context.runtime.statefiles import format_utc
from agent_context.runtime.status import StatusFile, TrackState, write_status
from agent_context.store import schema, sync

ENUM_AGE = 90
FAILED_TRACK_ADVICE = (
    "Review the failed track and discovery details above, fix the problem, then run `agent-context reconcile "
    "--ignore-backoff` to retry now; otherwise the retry waits for next_retry_after and the next hook."
)
UNREADABLE_STATUS_ADVICE = (
    "status.json cannot be read because of an I/O or permission error, or because it is not a regular file, so no "
    "writer will overwrite it. Check the permissions and the filesystem of {state_dir}, and that the path is a "
    "regular file."
)
NO_TRACK = {
    "last_result": None, "consecutive_failures": 0, "next_retry_after": None, "reason": None, "message": None,
    "failed_sources": [],
}


def _build(project, clock):
    """A clean index whose only source root was enumerated ENUM_AGE seconds before the clock."""
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()
    conn = sqlite3.connect(project.db_path)
    conn.execute("UPDATE source_roots SET last_enum_at = ?", (format_utc(clock.now() - timedelta(seconds=ENUM_AGE)),))
    conn.commit()
    conn.close()


def _merge(base, changes):
    merged = copy.deepcopy(base)
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _expected(project, clock, **changes):
    """The report of a clean index with nothing going on; every scenario states only what differs."""
    base = {
        "state": "clean", "reason": None, "exit_code": 0, "status_generation": None,
        "generated_at": format_utc(clock.now()), "state_dir": str(project.state_dir), "db_path": str(project.db_path),
        "db_state": "ok", "index_error": None,
        "status": {"file": "absent", "state": None, "operation": None, "run_id": None, "heartbeat_age_seconds": None},
        "full_sync": dict(NO_TRACK), "incremental": dict(NO_TRACK),
        "pending": {
            "full_sync_work": 0, "incremental_work": 0, "corrupt": 0, "processing": 0, "requests": 0,
            "oldest_created_at": None,
        },
        "pending_error": None,
        "wake": {
            "state": "none", "created_at": None, "owner_pid": None, "age_seconds": None, "stale_seconds": 60,
            "remaining_seconds": None,
        },
        "wake_token_error": None,
        "log_events": [],
        "worker_log_error": None,
        "source_roots": [{
            "source_root_id": "approved-memory", "kind": "approved_memory", "last_enum_status": "ok",
            "last_enum_at": format_utc(clock.now() - timedelta(seconds=ENUM_AGE)), "age_seconds": float(ENUM_AGE),
        }],
        "discovery": {
            "baseline": "present", "complete": True, "observed_repos": 0, "new": [], "vanished": [],
            "ownership_changed": [], "ambiguous": [], "scan_root_errors": [], "git_errors": [], "identity_error": None,
            "error": None,
        },
        "ingest_errors": {"by_kind": {}, "count": 0, "items": []},
    }
    return _merge(base, changes)


def _snapshot(project, clock):
    """(report as JSON without its suggestions, suggestions, exit code)."""
    report = collect(project.load(), clock=clock)
    data = json.loads(render_json(report))
    suggestions = data.pop("suggestions")
    assert data["exit_code"] == exit_code(report)
    return data, suggestions, exit_code(report)


def _idle(**fields):
    return replace(StatusFile.initial(), **fields)


def _running(clock, *, heartbeat_age, generation=7):
    return _idle(
        run_id="r1", state="running", operation="reconcile", started_at=clock.now() - timedelta(seconds=120),
        heartbeat_at=clock.now() - timedelta(seconds=heartbeat_age), status_generation=generation,
    )


def _failed_track(clock, *, result="failed", failures=2):
    return TrackState(
        result, failures, clock.now() + timedelta(seconds=30), "transaction_failed", "boom", ("src-a", "src-b"),
    )


def _track_json(clock, *, result="failed", failures=2):
    return {
        "last_result": result, "consecutive_failures": failures,
        "next_retry_after": format_utc(clock.now() + timedelta(seconds=30)), "reason": "transaction_failed",
        "message": "boom", "failed_sources": ["src-a", "src-b"],
    }


def _status_json(*, state="idle", operation=None, run_id=None, heartbeat_age=None):
    return {
        "file": "ok", "state": state, "operation": operation, "run_id": run_id, "heartbeat_age_seconds": heartbeat_age,
    }


# --- an index that works ----------------------------------------------------------------------------

def test_a_clean_index_is_reported_clean_with_nothing_to_suggest(project, clock):
    _build(project, clock)

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(project, clock)
    assert suggestions == [] and code == 0


def test_a_running_writer_with_a_fresh_heartbeat_is_running(project, clock):
    _build(project, clock)
    write_status(project.layout, _running(clock, heartbeat_age=10))

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="running", status_generation=7,
        status=_status_json(state="running", operation="reconcile", run_id="r1", heartbeat_age=10.0),
    )
    assert code == 0 and len(suggestions) == 1 and "no action is needed" in suggestions[0]


def test_a_pending_request_is_requested_and_counted(project, clock):
    _build(project, clock)
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="requested", reason="reconcile_request",
        pending={"full_sync_work": 1, "requests": 1, "oldest_created_at": format_utc(clock.now())},
    )
    assert code == 0 and any("`agent-context reconcile`" in text for text in suggestions)


def test_a_dirty_marker_is_requested_as_dirty_markers(project, clock, put_marker):
    _build(project, clock)
    put_marker(project.layout, project.canonical("a.md"))

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="requested", reason="dirty_markers",
        pending={"incremental_work": 1, "oldest_created_at": format_utc(clock.now())},
    )
    assert code == 0 and any("`agent-context reconcile`" in text for text in suggestions)


def test_an_index_that_never_completed_a_reconcile_is_requested_as_never_reconciled(project, clock, make_db):
    make_db(project.db_path, last_clean_generation=None)

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="requested", reason="never_reconciled",
        source_roots=[{
            "source_root_id": "approved-memory", "kind": "approved_memory", "last_enum_status": None,
            "last_enum_at": None, "age_seconds": None,
        }],
        discovery={"baseline": "none"},
    )
    assert code == 0 and any("No reconcile has completed yet" in text for text in suggestions)


def test_damaged_pending_files_are_counted_as_corrupt(project, clock):
    _build(project, clock)
    (project.layout.dirty_dir / f"{'a' * 64}.json").write_text("{", encoding="utf-8")
    (project.layout.requests_pending_dir / "20261008T000000000000Z-0123456789abcdef.yaml").write_text(": [", encoding="utf-8")

    data, _, code = _snapshot(project, clock)

    assert data["state"] == "requested" and data["reason"] == "reconcile_request" and code == 0
    assert {key: data["pending"][key] for key in ("full_sync_work", "incremental_work", "corrupt", "requests")} == {
        "full_sync_work": 2, "incremental_work": 0, "corrupt": 2, "requests": 1,
    }
    assert data["pending"]["oldest_created_at"] is not None


# --- an index with a problem -------------------------------------------------------------------------

def test_a_failed_full_sync_is_failed_with_its_backoff_and_sources(project, clock):
    _build(project, clock)
    write_status(project.layout, _idle(status_generation=4, full_sync=_failed_track(clock)))

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="failed", reason="full_sync_failed", exit_code=1, status_generation=4,
        status=_status_json(), full_sync=_track_json(clock),
    )
    assert code == 1 and suggestions == [FAILED_TRACK_ADVICE]


def test_the_failed_track_advice_does_not_depend_on_a_reason_or_failed_sources_being_recorded(project, clock):
    # A partial run caused only by an incomplete discovery has none of them (codex msg 1293, M1).
    _build(project, clock)
    bare = TrackState("partial", 1, clock.now() + timedelta(seconds=30), None, None, ())
    write_status(project.layout, _idle(status_generation=4, full_sync=bare))

    data, suggestions, code = _snapshot(project, clock)

    assert (data["state"], data["reason"], code) == ("failed", "full_sync_failed", 1)
    assert suggestions == [FAILED_TRACK_ADVICE]


@pytest.mark.parametrize("result", ["failed", "partial"])
def test_a_failed_or_partial_incremental_track_is_incremental_failed(project, clock, result):
    _build(project, clock)
    write_status(project.layout, _idle(status_generation=5, incremental=_failed_track(clock, result=result, failures=1)))

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="failed", reason="incremental_failed", exit_code=1, status_generation=5,
        status=_status_json(), incremental=_track_json(clock, result=result, failures=1),
    )
    assert code == 1 and suggestions == [FAILED_TRACK_ADVICE]


def test_a_heartbeat_stamped_in_the_future_is_shown_as_such_without_ago(project, clock):
    _build(project, clock)
    write_status(project.layout, _running(clock, heartbeat_age=-30))

    report = collect(project.load(), clock=clock)

    assert report.status.heartbeat_age_seconds == -30.0
    lines = render_text(report).splitlines()
    assert "status.json: ok state=running operation=reconcile heartbeat 30s in the future" in lines
    assert "in the future ago" not in render_text(report)


def test_a_writer_without_a_heartbeat_is_a_stale_worker_and_the_next_writer_recovers_it(project, clock):
    _build(project, clock)
    write_status(project.layout, _running(clock, heartbeat_age=61))

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="failed", reason="stale_worker", exit_code=1, status_generation=7,
        status=_status_json(state="running", operation="reconcile", run_id="r1", heartbeat_age=61.0),
    )
    assert code == 1
    assert len(suggestions) == 1
    assert "The next writer recovers its leftover work" in suggestions[0] and "`agent-context reconcile`" in suggestions[0]


def test_a_status_that_cannot_be_parsed_is_corrupt_and_a_writer_repairs_it(project, clock):
    _build(project, clock)
    project.layout.status.write_text("{broken", encoding="utf-8")

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="failed", reason="status_corrupt", exit_code=1,
        status={"file": "corrupt"}, full_sync=None, incremental=None,
    )
    assert code == 1
    assert len(suggestions) == 1
    assert "repair worker" in suggestions[0] and "`agent-context reconcile` repairs it now" in suggestions[0]
    assert "next writer will rebuild" not in suggestions[0]


def test_a_status_that_cannot_be_read_is_not_repaired_and_the_advice_says_so(project, clock, monkeypatch):
    _build(project, clock)
    write_status(project.layout, _idle(status_generation=4))

    def read(path):
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(status_module, "read_regular_file", read)

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="failed", reason="status_corrupt", exit_code=1,
        status={"file": "unreadable"}, full_sync=None, incremental=None,
    )
    assert code == 1
    assert len(suggestions) == 1
    assert suggestions == [UNREADABLE_STATUS_ADVICE.format(state_dir=project.state_dir)]


def test_a_status_path_that_is_not_a_regular_file_is_unreadable_and_the_advice_says_so(project, clock):
    _build(project, clock)
    project.layout.status.mkdir()

    data, suggestions, code = _snapshot(project, clock)

    assert data == _expected(
        project, clock, state="failed", reason="status_corrupt", exit_code=1,
        status={"file": "unreadable"}, full_sync=None, incremental=None,
    )
    assert code == 1 and suggestions == [UNREADABLE_STATUS_ADVICE.format(state_dir=project.state_dir)]
    assert project.layout.status.is_dir()


def test_a_state_directory_that_cannot_be_listed_is_reported_instead_of_raised(project, clock):
    _build(project, clock)
    shutil.rmtree(project.layout.dirty_dir)
    project.layout.dirty_dir.write_text("not a directory", encoding="utf-8")

    data, suggestions, code = _snapshot(project, clock)

    error = data["pending_error"]
    assert error is not None and "Not a directory" in error
    assert data == _expected(
        project, clock, state="failed", reason="state_unreadable", exit_code=1, pending=None, pending_error=error,
    )
    assert code == 1 and len(suggestions) == 1 and "cannot be read" in suggestions[0]


def test_a_state_dir_that_is_a_file_is_reported_without_raising(project, clock, make_db, tmp_path):
    base = project.load()
    db_path = make_db(tmp_path / "db" / "index.db", last_clean_generation=1)
    config = replace(base, local=replace(base.local, db_path=db_path))
    project.state_dir.write_text("not a directory", encoding="utf-8")

    report = collect(config, clock=clock)

    assert (report.state, report.reason, exit_code(report)) == ("failed", "state_unreadable", 1)
    assert report.status.file == "unreadable" and report.full_sync is None and report.incremental is None
    assert report.pending is None and "Not a directory" in report.pending_error
    assert report.wake.state == "none" and report.log_events == ()
    assert project.state_dir.read_text(encoding="utf-8") == "not a directory"


# --- an index that cannot be used --------------------------------------------------------------------

def _unavailable(project, clock, *, reason, db_state, **changes):
    return _expected(
        project, clock, state="unavailable", reason=reason, exit_code=1, db_state=db_state,
        source_roots=[{
            "source_root_id": "approved-memory", "kind": "approved_memory", "last_enum_status": None,
            "last_enum_at": None, "age_seconds": None,
        }],
        discovery={"baseline": "unavailable"}, **changes,
    )


def test_a_missing_index_asks_for_a_rebuild_and_creates_nothing(project, clock):
    data, suggestions, code = _snapshot(project, clock)

    assert data == _unavailable(project, clock, reason="no_index", db_state="missing")
    assert code == 1
    assert suggestions == ["There is no index yet: build it with `agent-context rebuild`."]
    assert not project.state_dir.exists()


def test_an_older_index_asks_for_a_rebuild(project, clock, make_db):
    make_db(project.db_path, schema_version=schema.SCHEMA_VERSION - 1)

    data, suggestions, code = _snapshot(project, clock)

    assert data == _unavailable(project, clock, reason="schema_mismatch", db_state="older")
    assert code == 1
    assert suggestions == ["The index was written by an older schema: `agent-context rebuild` recreates it."]


@pytest.mark.parametrize("damage", ["corrupt", "unreadable"])
def test_a_damaged_status_is_only_failed_when_the_index_works_otherwise_the_state_stays_unavailable(project, clock, damage):
    project.layout.ensure_dirs()
    if damage == "corrupt":
        project.layout.status.write_text("{broken", encoding="utf-8")
    else:
        project.layout.status.mkdir()

    report = collect(project.load(), clock=clock)

    assert (report.state, report.reason, report.status.file, exit_code(report)) == ("unavailable", "no_index", damage, 1)


def test_a_newer_index_is_never_downgraded(project, clock, make_db):
    make_db(project.db_path, schema_version=schema.SCHEMA_VERSION + 1)

    data, suggestions, code = _snapshot(project, clock)

    assert data == _unavailable(project, clock, reason="schema_newer", db_state="newer")
    assert code == 1 and len(suggestions) == 1
    assert "never downgraded" in suggestions[0] and "remove it by hand" in suggestions[0]


@pytest.mark.parametrize("kind", ["garbage", "foreign_sqlite", "non_wal"])
def test_a_file_that_may_not_be_our_index_is_left_for_a_human(project, clock, make_db, kind):
    project.db_path.parent.mkdir(parents=True)
    if kind == "garbage":
        project.db_path.write_bytes(b"this is not an sqlite database" * 20)
    elif kind == "foreign_sqlite":
        conn = sqlite3.connect(str(project.db_path))
        conn.execute("CREATE TABLE unrelated (x INTEGER)")
        conn.commit()
        conn.close()
    else:
        make_db(project.db_path, journal_mode="DELETE")

    data, suggestions, code = _snapshot(project, clock)

    assert data == _unavailable(project, clock, reason="schema_mismatch", db_state="unrecognized")
    assert code == 1 and len(suggestions) == 1
    assert "Nothing is deleted automatically" in suggestions[0] and "remove it by hand" in suggestions[0]
    assert str(project.db_path) in suggestions[0]


def test_an_unavailable_index_still_reports_the_status_generation_and_tracks(project, clock):
    project.layout.ensure_dirs()
    write_status(project.layout, _idle(status_generation=9, full_sync=_failed_track(clock)))

    data, _, code = _snapshot(project, clock)

    assert data["state"] == "unavailable" and data["reason"] == "no_index" and code == 1
    assert data["status_generation"] == 9 and data["full_sync"] == _track_json(clock)


def test_an_index_whose_tables_cannot_be_read_is_reported_not_raised(project, clock):
    _build(project, clock)
    conn = sqlite3.connect(project.db_path)
    conn.execute("DROP TABLE source_roots")
    conn.commit()
    conn.close()

    data, _, code = _snapshot(project, clock)

    assert "no such table" in data["index_error"]
    assert data["state"] == "clean" and code == 0 and data["db_state"] == "ok"
    assert data["source_roots"] == [{
        "source_root_id": "approved-memory", "kind": "approved_memory", "last_enum_status": None,
        "last_enum_at": None, "age_seconds": None,
    }]
    assert data["discovery"]["baseline"] == "unavailable"


# --- the same facts in every shape ---------------------------------------------------------------------

def _arrange_clean(project, clock, monkeypatch):
    _build(project, clock)


def _arrange_running(project, clock, monkeypatch):
    _build(project, clock)
    write_status(project.layout, _running(clock, heartbeat_age=1))


def _arrange_requested(project, clock, monkeypatch):
    _build(project, clock)
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)


def _arrange_failed(project, clock, monkeypatch):
    _build(project, clock)
    write_status(project.layout, _idle(full_sync=_failed_track(clock)))


def _arrange_corrupt(project, clock, monkeypatch):
    _build(project, clock)
    project.layout.status.write_text("{broken", encoding="utf-8")


def _arrange_unavailable(project, clock, monkeypatch):
    pass


SCENARIOS = [
    (_arrange_clean, "clean", None, 0),
    (_arrange_running, "running", None, 0),
    (_arrange_requested, "requested", "reconcile_request", 0),
    (_arrange_failed, "failed", "full_sync_failed", 1),
    (_arrange_corrupt, "failed", "status_corrupt", 1),
    (_arrange_unavailable, "unavailable", "no_index", 1),
]


@pytest.mark.parametrize(("arrange", "state", "reason", "code"), SCENARIOS)
def test_json_and_text_both_state_the_observed_state_and_agree_on_the_exit_code(
    project, clock, monkeypatch, arrange, state, reason, code,
):
    arrange(project, clock, monkeypatch)

    report = collect(project.load(), clock=clock)
    as_json = json.loads(render_json(report))
    as_text = render_text(report)

    assert (as_json["state"], as_json["reason"], as_json["exit_code"], exit_code(report)) == (state, reason, code, code)
    expected_line = f"state: {state}" + (f" ({reason})" if reason else "")
    assert as_text.splitlines()[0] == expected_line
    assert as_text.splitlines()[1] == f"exit code: {code}"
    assert not as_text.endswith("\n") and not render_json(report).endswith("\n")


def test_a_discovery_identity_violation_is_exit_3_whatever_the_state(project, clock):
    _build(project, clock)
    report = collect(project.load(), clock=clock)
    assert exit_code(report) == 0

    violated = replace(report, discovery=replace(report.discovery, identity_error="two locations hash alike"))

    assert exit_code(violated) == 3
    assert json.loads(render_json(violated))["exit_code"] == 3
    assert "identity invariant violated: two locations hash alike" in render_text(violated)
    assert render_text(violated).splitlines()[0] == "state: clean"


def test_the_text_report_lists_the_failed_sources_of_a_track(project, clock):
    _build(project, clock)
    write_status(project.layout, _idle(full_sync=_failed_track(clock)))

    text = render_text(collect(project.load(), clock=clock))

    assert "  reason: transaction_failed (boom)" in text.splitlines()
    assert "  failed_sources: src-a, src-b" in text.splitlines()


def record_data_source(case_id: str, test_id: str, mode: str, detail: str) -> None:
    """Append a BDD data-source audit record to $AC_RUN_DIR/data-sources.jsonl when running under ac_trace."""
    run_dir = os.environ.get("AC_RUN_DIR", "").strip()
    if not run_dir:
        return
    out_path = Path(run_dir) / "data-sources.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    record = {"case": case_id, "test": test_id, "mode": mode, "detail": detail}
    with out_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _unlink_db(db_path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)


def test_ACTR_S03_2_doctor_collect_handles_missing_incompatible_or_dropped_ingest_errors_table(
    project, clock, make_db,
):
    record_data_source(
        "ACTR_S03_2",
        "tests.runtime.test_doctor_states::test_ACTR_S03_2_doctor_collect_handles_missing_incompatible_or_dropped_ingest_errors_table",
        "fake",
        "tmp_path doctor.collect against missing DB, mismatched schema_version, and dropped ingest_errors table",
    )

    # (a) 刪除 DB (no_index)
    _build(project, clock)
    _unlink_db(project.db_path)
    r_missing = collect(project.load(), clock=clock)

    # (b) schema_version 不相容 (schema_newer)
    make_db(project.db_path, schema_version=999)
    r_newer = collect(project.load(), clock=clock)

    # (c) DROP TABLE ingest_errors
    _unlink_db(project.db_path)
    _build(project, clock)
    conn = sqlite3.connect(project.db_path)
    conn.execute("DROP TABLE ingest_errors")
    conn.commit()
    conn.close()
    r_dropped = collect(project.load(), clock=clock)

    # AC-ASSERT: ACTR_S03_2 doctor.collect safely falls back to empty ingest_errors on missing, incompatible, or damaged DB
    assert hasattr(r_missing, "ingest_errors"), "DoctorReport must expose ingest_errors"
    assert hasattr(r_newer, "ingest_errors"), "DoctorReport must expose ingest_errors"
    assert hasattr(r_dropped, "ingest_errors"), "DoctorReport must expose ingest_errors"

    empty_json = {"count": 0, "by_kind": {}, "items": []}
    for report in (r_missing, r_newer, r_dropped):
        assert report.ingest_errors.count == 0
        assert report.ingest_errors.by_kind == {}
        assert report.ingest_errors.items == ()
        assert to_dict(report)["ingest_errors"] == empty_json
        assert json.loads(render_json(report))["ingest_errors"] == empty_json

    assert (r_missing.state, r_missing.reason, exit_code(r_missing)) == ("unavailable", "no_index", 1)
    assert (r_newer.state, r_newer.reason, exit_code(r_newer)) == ("unavailable", "schema_newer", 1)
    assert r_dropped.state == "clean" and exit_code(r_dropped) == 0


def test_read_index_holds_single_read_snapshot_across_concurrent_writer_commit(project, clock, monkeypatch):
    _build(project, clock)

    opened_conns: list[sqlite3.Connection] = []
    orig_open_reader = doctor.schema.open_reader
    orig_read_meta = doctor.schema.read_meta
    writer_committed = False

    def tracking_open_reader(db_path: Path) -> sqlite3.Connection:
        conn = orig_open_reader(db_path)
        opened_conns.append(conn)
        return conn

    def read_meta_then_concurrent_commit(conn: sqlite3.Connection):
        nonlocal writer_committed
        meta = orig_read_meta(conn)
        if not conn.in_transaction or writer_committed:
            return meta
        writer = schema.open_writer(project.db_path)
        try:
            writer.execute("BEGIN")
            writer.execute(
                "INSERT INTO ingest_errors "
                "(source_root_id, relative_path, canonical_path, error_kind, message, ingest_fingerprint, first_seen, last_seen) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "approved-memory",
                    "concurrent_late.md",
                    str(project.approved / "concurrent_late.md"),
                    "too_large",
                    "concurrent writer committed after BEGIN snapshot",
                    "fp-late",
                    format_utc(clock.now()),
                    format_utc(clock.now()),
                ),
            )
            writer.execute("COMMIT")
            writer_committed = True
        finally:
            writer.close()
        return meta

    monkeypatch.setattr(doctor.schema, "open_reader", tracking_open_reader)
    monkeypatch.setattr(doctor.schema, "read_meta", read_meta_then_concurrent_commit)

    report = collect(project.load(), clock=clock)

    assert writer_committed
    assert report.index_error is None
    assert report.ingest_errors.count == 0
    assert report.ingest_errors.by_kind == {}
    assert report.ingest_errors.items == ()
    assert len(opened_conns) >= 1
    for conn in opened_conns:
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")

    monkeypatch.undo()
    next_report = collect(project.load(), clock=clock)
    assert next_report.ingest_errors.count == 1
    assert next_report.ingest_errors.items[0].relative_path == "concurrent_late.md"
