import json
import shutil
import sqlite3
from pathlib import Path

import pytest
import yaml

from agent_context.cli import main
from agent_context.runtime import coordinator, worker


@pytest.fixture(autouse=True)
def _never_start_a_real_worker(monkeypatch):
    """The commands now wake detached workers like a hook would; none of these tests may start one."""
    monkeypatch.setattr(worker, "spawn_detached", lambda config_args, layout: (lambda token_id: None))


def _write_project_config(tmp_path):
    config_dir = tmp_path / "config"
    policies = {
        "approved_memory": {
            "authority_ceiling": "approved", "default_authority": "approved", "default_scope": "global",
            "default_policy": "auto-body", "include_globs": ["*.md"], "exclude_globs": [],
            "status_map": {}, "max_file_bytes": 1048576, "chunked": False,
        },
    }
    overrides = {"documents": {}, "project_aliases": {"claude_project_slug": {}}}
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "source-policies.yaml").write_text(yaml.safe_dump(policies), encoding="utf-8")
    (config_dir / "metadata-overrides.yaml").write_text(yaml.safe_dump(overrides), encoding="utf-8")

    approved_dir = tmp_path / "approved"
    approved_dir.mkdir()
    (approved_dir / "a.md").write_text("---\nname: a\n---\nBody.\n", encoding="utf-8")

    local = {
        "roots": [{"source_root_id": "approved-memory", "kind": "approved_memory", "path": str(approved_dir), "canonical": True, "required": True}],
        "scan_roots": [], "discovered_sources": [], "wake": {},
        "state_dir": str(tmp_path / "state"), "db_path": str(tmp_path / "state" / "index.db"),
    }
    local_path = tmp_path / "sources.local.yaml"
    local_path.write_text(yaml.safe_dump(local), encoding="utf-8")
    return config_dir, local_path


def _run(tmp_path, capsys, command, *extra):
    config_dir, local_path = tmp_path / "config", tmp_path / "sources.local.yaml"
    if not config_dir.exists():
        _write_project_config(tmp_path)
    exit_code = main([command, "--config-dir", str(config_dir), "--local-config", str(local_path), *extra])
    captured = capsys.readouterr()
    return exit_code, captured


def _json_line(captured):
    lines = captured.out.strip().splitlines()
    assert len(lines) == 1, captured.out
    return json.loads(lines[0])


def test_cli_rebuild_prints_one_json_line_with_run_result_fields_and_exits_0(tmp_path, capsys):
    exit_code, captured = _run(tmp_path, capsys, "rebuild")

    assert exit_code == 0
    payload = _json_line(captured)
    assert set(payload) == {
        "outcome", "reason_code", "documents_written", "documents_deleted", "ingest_errors",
        "failed_sources", "clean", "index_generation", "message", "processed", "skipped_sources",
        "next_retry_after", "launch", "status_write_failed", "disposition_failed",
    }
    assert (payload["next_retry_after"], payload["launch"], payload["status_write_failed"], payload["disposition_failed"]) == (
        None, None, None, False,
    )
    assert payload["outcome"] == "succeeded"
    assert payload["documents_written"] == 1
    assert payload["index_generation"] == 1
    assert payload["failed_sources"] == []
    assert payload["processed"] == []


def test_cli_reconcile_without_an_index_is_a_first_build_and_exits_0(tmp_path, capsys):
    # Plan 2a deferred this as no_index; spec 6.3 (v3.7) turns any full sync on a missing index into the first build.
    exit_code, captured = _run(tmp_path, capsys, "reconcile")

    assert exit_code == 0
    payload = _json_line(captured)
    assert payload["outcome"] == "succeeded"
    assert payload["documents_written"] == 1
    assert payload["index_generation"] == 1


def test_cli_reconcile_after_rebuild_writes_nothing(tmp_path, capsys):
    _run(tmp_path, capsys, "rebuild")

    exit_code, captured = _run(tmp_path, capsys, "reconcile")

    assert exit_code == 0
    payload = _json_line(captured)
    assert payload["outcome"] == "succeeded"
    assert payload["documents_written"] == 0
    assert payload["index_generation"] == 1


def test_cli_reconcile_unknown_source_exits_2(tmp_path, capsys):
    _run(tmp_path, capsys, "rebuild")

    exit_code, captured = _run(tmp_path, capsys, "reconcile", "--source", "nope")

    assert exit_code == 2
    payload = _json_line(captured)
    assert payload["outcome"] == "failed"
    assert payload["reason_code"] == "config_error"
    assert "nope" in payload["message"]
    assert list((tmp_path / "state" / "requests" / "pending").iterdir()) == []


def test_cli_reconcile_unknown_source_without_an_index_exits_2_and_leaves_no_request(tmp_path, capsys):
    exit_code, captured = _run(tmp_path, capsys, "reconcile", "--source", "nope")

    assert exit_code == 2
    payload = _json_line(captured)
    assert (payload["outcome"], payload["reason_code"]) == ("failed", "config_error")
    assert not (tmp_path / "state" / "requests").exists()
    assert not (tmp_path / "state" / "index.db").exists()


def test_cli_reconcile_source_option_is_repeatable(tmp_path, capsys, monkeypatch):
    seen = {}

    def _fake_run_writer(config, request, *, spawner, clock=None):
        seen["request"] = request
        return coordinator.CoordinatorResult("succeeded", None, None, None, None, None, None, False)

    monkeypatch.setattr(coordinator, "run_writer", _fake_run_writer)

    exit_code, _ = _run(tmp_path, capsys, "reconcile", "--source", "a", "--source", "b", "--wait", "2.5")

    assert exit_code == 0
    assert seen["request"] == coordinator.RunRequest("manual_reconcile", sources=("a", "b"), wait_seconds=2.5)


def test_cli_reconcile_partial_exits_1(tmp_path, capsys):
    _run(tmp_path, capsys, "rebuild")
    shutil.rmtree(tmp_path / "approved")

    exit_code, captured = _run(tmp_path, capsys, "reconcile")

    assert exit_code == 1
    payload = _json_line(captured)
    assert payload["outcome"] == "partial"
    assert payload["failed_sources"] == ["approved-memory"]


def test_cli_rebuild_not_clean_exits_1(tmp_path, capsys):
    _write_project_config(tmp_path)
    shutil.rmtree(tmp_path / "approved")

    exit_code, captured = _run(tmp_path, capsys, "rebuild")

    assert exit_code == 1
    payload = _json_line(captured)
    assert payload["reason_code"] == "incomplete_run"


def test_cli_index_resolves_relative_paths_against_cwd_option(tmp_path, capsys):
    _run(tmp_path, capsys, "rebuild")
    (tmp_path / "approved" / "b.md").write_text("---\nname: b\n---\nBody two.\n", encoding="utf-8")

    exit_code, captured = _run(tmp_path, capsys, "index", "--paths", "b.md", "--cwd", str(tmp_path / "approved"))

    assert exit_code == 0
    payload = _json_line(captured)
    assert payload["outcome"] == "succeeded"
    assert payload["documents_written"] == 1
    assert payload["processed"] == [["approved-memory", "b.md"]]


def test_cli_index_ignores_a_path_outside_every_root_and_exits_0(tmp_path, capsys):
    _run(tmp_path, capsys, "rebuild")
    (tmp_path / "approved" / "b.md").write_text("---\nname: b\n---\nBody two.\n", encoding="utf-8")
    outside = tmp_path / "elsewhere" / "x.md"

    exit_code, captured = _run(tmp_path, capsys, "index", "--paths", str(tmp_path / "approved" / "b.md"), str(outside))

    assert exit_code == 0
    payload = _json_line(captured)
    assert payload["outcome"] == "succeeded"
    assert payload["processed"] == [["approved-memory", "b.md"]]


def test_cli_index_with_an_unprocessed_target_is_partial_and_exits_1(tmp_path, capsys):
    _run(tmp_path, capsys, "rebuild")
    shutil.rmtree(tmp_path / "approved")

    exit_code, captured = _run(tmp_path, capsys, "index", "--paths", str(tmp_path / "approved" / "a.md"))

    assert exit_code == 1
    payload = _json_line(captured)
    assert payload["outcome"] == "partial"
    assert payload["failed_sources"] == ["approved-memory"]
    assert payload["processed"] == []


def test_cli_index_defaults_cwd_to_the_process_cwd(tmp_path, capsys, monkeypatch):
    _run(tmp_path, capsys, "rebuild")
    (tmp_path / "approved" / "b.md").write_text("---\nname: b\n---\nBody two.\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path / "approved")

    exit_code, captured = _run(tmp_path, capsys, "index", "--paths", "b.md")

    assert exit_code == 0
    assert _json_line(captured)["documents_written"] == 1


def test_cli_index_without_an_index_is_deferred_and_exits_0(tmp_path, capsys):
    exit_code, captured = _run(tmp_path, capsys, "index", "--paths", str(tmp_path / "approved" / "a.md"))

    assert exit_code == 0
    payload = _json_line(captured)
    assert payload["outcome"] == "deferred"
    assert payload["reason_code"] == "no_index"


_UNUSABLE_INDEX_KINDS = ["arbitrary_bytes", "empty_file", "foreign_sqlite_without_meta"]


def _make_unusable_index(db_path: Path, kind: str) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "arbitrary_bytes":
        db_path.write_bytes(b"this is not an sqlite database\n" * 16)
    elif kind == "empty_file":
        db_path.write_bytes(b"")
    else:
        conn = sqlite3.connect(str(db_path), isolation_level=None)
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("CREATE TABLE notes (body TEXT)")
        conn.close()


@pytest.mark.parametrize("kind", _UNUSABLE_INDEX_KINDS)
def test_cli_rebuild_reports_an_unusable_index_file_as_failed_and_exits_1_without_a_traceback(tmp_path, capsys, kind):
    _write_project_config(tmp_path)
    db_path = tmp_path / "state" / "index.db"
    _make_unusable_index(db_path, kind)
    before = db_path.read_bytes()

    exit_code, captured = _run(tmp_path, capsys, "rebuild")

    assert exit_code == 1
    payload = _json_line(captured)
    assert payload["outcome"] == "failed"
    assert payload["reason_code"] == "schema_mismatch"
    assert str(db_path) in payload["message"]
    assert captured.err == ""
    assert db_path.read_bytes() == before


@pytest.mark.parametrize("kind", _UNUSABLE_INDEX_KINDS)
def test_cli_index_defers_an_unusable_index_file_and_exits_0_without_a_traceback(tmp_path, capsys, kind):
    _write_project_config(tmp_path)
    db_path = tmp_path / "state" / "index.db"
    _make_unusable_index(db_path, kind)
    before = db_path.read_bytes()

    exit_code, captured = _run(tmp_path, capsys, "index", "--paths", str(tmp_path / "approved" / "a.md"))

    assert exit_code == 0
    payload = _json_line(captured)
    assert payload["outcome"] == "deferred"
    assert payload["reason_code"] == "schema_mismatch"
    assert str(db_path) in payload["message"]
    assert captured.err == ""
    assert db_path.read_bytes() == before


@pytest.mark.parametrize("wait", ["nan", "inf", "-1"])
@pytest.mark.parametrize("command_args", [("rebuild",), ("reconcile",), ("index", "--paths", "a.md")])
def test_cli_wait_must_be_a_finite_non_negative_number_and_never_tries_the_lock(tmp_path, capsys, monkeypatch, command_args, wait):
    def _must_not_lock(*args, **kwargs):
        raise AssertionError("an invalid --wait must be rejected before any lock attempt")

    monkeypatch.setattr(coordinator, "WriterLock", _must_not_lock)

    with pytest.raises(SystemExit) as excinfo:
        _run(tmp_path, capsys, command_args[0], *command_args[1:], "--wait", wait)

    assert excinfo.value.code == 2
    assert "--wait" in capsys.readouterr().err
    assert not (tmp_path / "state" / "writer.lock").exists()


def test_cli_missing_config_exits_2_with_one_stderr_line_and_no_stdout(tmp_path, capsys):
    exit_code = main(["rebuild", "--config-dir", str(tmp_path / "nope"), "--local-config", str(tmp_path / "nope.yaml")])

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert captured.err.startswith("agent-context: ")
    assert "Traceback" not in captured.err


def test_cli_repo_identity_collision_exits_3_with_identity_collision_reason(tmp_path, capsys, monkeypatch):
    from agent_context.ownership.identity import RepoIdentityCollisionError
    import agent_context.pipeline as pipeline_module

    def _boom(evidence):
        raise RepoIdentityCollisionError("repo-local:deadbeef", [Path("/a/.git"), Path("/b/.git")])

    monkeypatch.setattr(pipeline_module, "classify_repo_evidence", _boom)

    exit_code, captured = _run(tmp_path, capsys, "rebuild")

    assert exit_code == 3
    assert _json_line(captured)["reason_code"] == "identity_collision"


@pytest.mark.parametrize(
    ("outcome", "reason_code", "expected_exit"),
    [
        ("succeeded", None, 0),
        ("completed_with_errors", None, 0),
        ("deferred", "lock_busy", 0),
        ("deferred", "no_index", 0),
        ("deferred", "schema_mismatch", 0),
        ("deferred", "backoff", 0),
        ("partial", None, 1),
        ("failed", "transaction_failed", 1),
        ("failed", "incomplete_run", 1),
        ("failed", "schema_newer", 1),
        ("failed", "schema_mismatch", 1),
        ("failed", "state_write_failed", 1),
        ("failed", "state_io_failed", 1),
        ("failed", "config_error", 2),
        ("failed", "identity_collision", 3),
    ],
)
def test_cli_exit_code_table(tmp_path, capsys, monkeypatch, outcome, reason_code, expected_exit):
    monkeypatch.setattr(
        coordinator, "run_writer",
        lambda config, request, *, spawner, clock=None: coordinator.CoordinatorResult(outcome, reason_code, None, None, None, None, None, False),
    )

    exit_code, captured = _run(tmp_path, capsys, "rebuild")

    assert exit_code == expected_exit
    assert _json_line(captured)["outcome"] == outcome
