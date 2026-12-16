"""`agent-context doctor [--json]` (spec 6.1, C14): one report on stdout, the observed state in both
formats, and the exit codes 0 / 1 / 2 / 3."""
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from agent_context.cli import build_parser, main
from agent_context.ownership.identity import RepoIdentityCollisionError
from agent_context.runtime import doctor, worker
from agent_context.runtime.status import StatusFile, TrackState, write_status
from agent_context.store import sync


@pytest.fixture(autouse=True)
def no_worker(monkeypatch):
    """doctor never starts anything; if it ever tried, the test would see it here: one entry when
    the spawner factory is asked for, one more when the spawner it returns is called."""
    calls: list[tuple[str, ...]] = []

    def factory(config_args, layout):
        calls.append(("factory",))

        def spawn(token_id):
            calls.append(("spawn", token_id))

        return spawn

    monkeypatch.setattr(worker, "spawn_detached", factory)
    return calls


def _doctor(project, capsys, *extra):
    code = main(["doctor", "--config-dir", str(project.config_dir), "--local-config", str(project.local_config), *extra])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _build(project):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()


def test_json_is_one_object_that_states_the_observed_state(project, capsys):
    _build(project)

    code, out, err = _doctor(project, capsys, "--json")

    assert code == 0 and err == ""
    report = json.loads(out)
    assert out.count("\n") > 1 and out.endswith("}\n"), "indented JSON, one object, one trailing newline"
    assert (report["state"], report["reason"], report["exit_code"]) == ("clean", None, 0)
    assert report["state_dir"] == str(project.state_dir)


def test_text_is_the_default_and_starts_with_the_observed_state(project, capsys):
    _build(project)

    code, out, err = _doctor(project, capsys)

    assert code == 0 and err == ""
    assert out.splitlines()[0] == "state: clean"
    assert out.splitlines()[1] == "exit code: 0"
    assert "suggestions: none" in out


def test_a_missing_index_exits_1_in_both_formats_and_names_the_command_to_run(project, capsys):
    code_json, out_json, _ = _doctor(project, capsys, "--json")
    code_text, out_text, _ = _doctor(project, capsys)

    assert code_json == code_text == 1
    assert json.loads(out_json)["state"] == "unavailable" and json.loads(out_json)["reason"] == "no_index"
    assert out_text.splitlines()[0] == "state: unavailable (no_index)"
    assert "`agent-context rebuild`" in out_text
    assert not project.state_dir.exists()


def test_a_corrupt_status_exits_1(project, capsys):
    _build(project)
    project.layout.status.write_text("{broken", encoding="utf-8")

    code, out, _ = _doctor(project, capsys, "--json")

    assert code == 1
    assert (json.loads(out)["state"], json.loads(out)["reason"]) == ("failed", "status_corrupt")
    assert project.layout.status.read_text(encoding="utf-8") == "{broken", "doctor repairs nothing"


def test_a_worker_log_that_is_not_a_regular_file_is_reported_in_both_formats_and_the_exit_code_stays_0(project, capsys):
    _build(project)
    (project.layout.logs_dir / "worker.log").symlink_to(os.devnull)
    problem = "worker.log is not a regular file; automatic detached workers cannot start"

    code_json, out_json, _ = _doctor(project, capsys, "--json")
    code_text, out_text, _ = _doctor(project, capsys)

    assert code_json == code_text == 0
    report = json.loads(out_json)
    assert (report["state"], report["exit_code"], report["worker_log_error"], report["log_events"]) == ("clean", 0, problem, [])
    assert out_text.splitlines()[:2] == ["state: clean", "exit code: 0"]
    assert problem in out_text.splitlines()


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_a_lone_surrogate_in_a_parseable_status_json_is_printed_as_the_replacement_character(project, child_env, fmt):
    # A hand edit can leave a lone high or low surrogate that JSON accepts; a strict UTF-8 stdout must still get the report.
    _build(project)
    message = "bad HIGH byte LOW \u00e9\u96ea\U0001f600"
    write_status(
        project.layout, replace(StatusFile.initial(), full_sync=TrackState("failed", 1, None, "transaction_failed", message, ())),
    )
    raw = project.layout.status.read_text(encoding="utf-8")
    assert raw.count("HIGH") == 1 and raw.count("LOW") == 1
    project.layout.status.write_text(raw.replace("HIGH", "\\ud800").replace("LOW", "\\udc80"), encoding="utf-8")
    stored = json.loads(project.layout.status.read_text(encoding="utf-8"))["full_sync"]["last_message"]
    assert (stored[4], stored[11]) == ("\ud800", "\udc80")

    completed = subprocess.run(
        [sys.executable, "-m", "agent_context.cli", "doctor", *(["--json"] if fmt == "json" else []),
         "--config-dir", str(project.config_dir), "--local-config", str(project.local_config)],
        env={**child_env, "PYTHONIOENCODING": "utf-8:strict"}, stdin=subprocess.DEVNULL, capture_output=True, check=False,
        timeout=30,
    )

    assert completed.stderr == b"", completed.stderr.decode("utf-8", errors="replace")
    out = completed.stdout.decode("utf-8")
    assert "bad \ufffd byte \ufffd \u00e9\u96ea\U0001f600" in out
    assert not any(0xD800 <= ord(char) <= 0xDFFF for char in out)
    if fmt == "json":
        assert json.loads(out)["exit_code"] == completed.returncode
        assert json.loads(out)["full_sync"]["message"] == "bad \ufffd byte \ufffd \u00e9\u96ea\U0001f600"
    else:
        assert f"exit code: {completed.returncode}" in out.splitlines()


def test_a_configuration_error_exits_2_with_one_line_on_stderr_and_nothing_on_stdout(project, capsys):
    project.local_config.unlink()

    code, out, err = _doctor(project, capsys, "--json")

    assert code == 2 and out == ""
    assert err.startswith("agent-context: ") and err.count("\n") == 1


def test_an_identity_invariant_violation_exits_3_but_still_prints_the_report(project, capsys, monkeypatch):
    _build(project)

    def collision(config):
        raise RepoIdentityCollisionError("repo-local:abc", [project.root / "x", project.root / "y"])

    monkeypatch.setattr(doctor, "plan_run", collision)

    code_json, out_json, err = _doctor(project, capsys, "--json")
    code_text, out_text, _ = _doctor(project, capsys)

    assert code_json == code_text == 3 and err == ""
    report = json.loads(out_json)
    assert report["state"] == "clean" and report["exit_code"] == 3
    assert "repo-local:abc" in report["discovery"]["identity_error"]
    assert out_text.splitlines()[0] == "state: clean" and out_text.splitlines()[1] == "exit code: 3"


def test_doctor_is_a_subcommand_with_only_the_config_options_and_json():
    args = build_parser().parse_args(["doctor"])
    assert args.command == "doctor" and args.json is False
    assert build_parser().parse_args(["doctor", "--json"]).json is True
    with pytest.raises(SystemExit):
        build_parser().parse_args(["doctor", "--wait", "1"])


def test_doctor_starts_no_worker_and_leaves_the_state_alone(project, capsys, no_worker, dir_snapshot):
    _build(project)
    before = {name: value for name, value in dir_snapshot(project.state_dir).items() if not name.startswith("index.db-")}

    _doctor(project, capsys, "--json")

    after = {name: value for name, value in dir_snapshot(project.state_dir).items() if not name.startswith("index.db-")}
    assert after == before and no_worker == []


def test_importing_the_cli_does_not_load_doctor_or_the_sync_core(child_env):
    probe = (
        "import sys, agent_context.cli\n"
        "print(sorted(m for m in sys.modules if m in ('agent_context.runtime.doctor', 'agent_context.pipeline')))\n"
    )

    completed = subprocess.run([sys.executable, "-c", probe], env=child_env, capture_output=True, text=True, check=False)

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "[]"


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


def test_ACTR_S03_1_doctor_cli_reports_ingest_errors_while_state_stays_clean(project, clock, capsys):
    record_data_source(
        "ACTR_S03_1",
        "tests.runtime.test_doctor_cli::test_ACTR_S03_1_doctor_cli_reports_ingest_errors_while_state_stays_clean",
        "fake",
        "tmp_path repo with oversized and invalid-utf8 files rebuilt via sync.rebuild and inspected via cli doctor",
    )
    project.write_doc("a.md")
    (project.approved / "oversized.md").write_bytes(b"x" * (1_048_576 + 1))
    (project.approved / "bad_utf8.md").write_bytes(b"\xff\xfe")

    result = sync.rebuild(project.load())
    assert result.outcome == "completed_with_errors" and result.clean and result.ingest_errors == 2
    project.layout.ensure_dirs()

    code_json, out_json, err_json = _doctor(project, capsys, "--json")
    code_text, out_text, err_text = _doctor(project, capsys)

    # AC-ASSERT: ACTR_S03_1 doctor json and text expose ingest_errors summary and details while keeping state clean and exit 0
    assert code_json == 0 and err_json == ""
    data = json.loads(out_json)
    assert data["state"] == "clean" and data["exit_code"] == 0
    assert "ingest_errors" in data
    ingest_errors = data["ingest_errors"]
    assert ingest_errors["count"] == 2
    assert ingest_errors["by_kind"] == {"too_large": 1, "utf8_decode": 1}
    items = ingest_errors["items"]
    assert len(items) == 2
    assert items[0]["source_root_id"] == "approved-memory"
    assert items[0]["relative_path"] == "bad_utf8.md"
    assert items[0]["error_kind"] == "utf8_decode"
    assert isinstance(items[0]["message"], str) and items[0]["message"] != ""
    assert items[1]["source_root_id"] == "approved-memory"
    assert items[1]["relative_path"] == "oversized.md"
    assert items[1]["error_kind"] == "too_large"
    assert isinstance(items[1]["message"], str) and "max_file_bytes" in items[1]["message"]

    assert code_text == 0 and err_text == ""
    text_lines = out_text.splitlines()
    assert text_lines[0] == "state: clean"
    assert text_lines[1] == "exit code: 0"
    assert "ingest errors: 2 (too_large=1, utf8_decode=1)" in text_lines
    for item in items:
        expected_line = f"  {item['source_root_id']}/{item['relative_path']} [{item['error_kind']}]: {item['message']}"
        assert expected_line in text_lines

    report = doctor.collect(project.load(), clock=clock)
    assert not doctor.render_text(report).endswith("\n")
    assert not doctor.render_json(report).endswith("\n")
