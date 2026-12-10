"""CLI wiring tests for ``agent-context workflow ...`` (M5)."""
from __future__ import annotations

import io
import json
import shutil
from pathlib import Path

from agent_context.cli import main
from agent_context.workflow_adapter import entry
from agent_context.workflow_adapter.contract import (
    EXIT_CONFIG_ERROR,
    EXIT_OK,
    EXIT_RESOURCE_UNAVAILABLE,
    EXIT_USAGE_ERROR,
    EXIT_VERIFICATION_FAILED,
)
from tests.query.conftest import SHIPPED_CONFIG


def _with_ranker(indexed_project):
    ranker_dst = indexed_project.config_dir / "ranker.yaml"
    if not ranker_dst.exists():
        shutil.copy(SHIPPED_CONFIG / "ranker.yaml", ranker_dst)
    return indexed_project


def _run_entry(argv: list[str]) -> tuple[int, dict, str, list[str]]:
    out = io.StringIO()
    err = io.StringIO()
    code = entry.run(argv, stdout=out, stderr=err)
    out_lines = out.getvalue().splitlines()
    assert len(out_lines) == 1, f"expected single-line JSON stdout, got: {out.getvalue()!r}"
    return code, json.loads(out_lines[0]), err.getvalue(), out_lines


def test_workflow_cli_explorer_planner_builder_auditor_end_to_end(
    indexed_project, tmp_path: Path, capsys
) -> None:
    _with_ranker(indexed_project)
    cfg_args = [
        "--config-dir", str(indexed_project.config_dir),
        "--local-config", str(indexed_project.local_config),
    ]

    # 1. Via cli.main early dispatch (explorer)
    rc = main(["workflow", "explorer", "--text", "reviewable commits", *cfg_args])
    captured = capsys.readouterr()
    assert rc == EXIT_OK
    assert captured.err == ""
    lines = captured.out.splitlines()
    assert len(lines) == 1
    body = json.loads(lines[0])
    assert body["role"] == "explorer"
    assert body["ok"] is True
    assert body["payload"]["result"] == "HITS"

    # 2. planner
    code_p, body_p, err_p, _ = _run_entry(["planner", "--text", "deployment procedure", *cfg_args])
    assert code_p == EXIT_OK
    assert err_p == ""
    assert body_p["role"] == "planner"
    assert body_p["payload"]["constraints"]
    assert any(h["reason"] == "superseded" for h in body_p["payload"]["excluded"])

    # 3. builder (pass and fail)
    code_b, body_b, err_b, _ = _run_entry(
        ["builder", "--doc", "approved-memory/deploy-active.md", *cfg_args]
    )
    assert code_b == EXIT_OK
    assert err_b == ""
    assert body_b["ok"] is True

    code_bf, body_bf, err_bf, _ = _run_entry(
        ["builder", "--doc", "approved-memory/deploy-old.md", *cfg_args]
    )
    assert code_bf == EXIT_VERIFICATION_FAILED
    assert body_bf["ok"] is False
    assert err_bf.startswith("DOC_SUPERSEDED:")

    # 4. auditor
    report = tmp_path / "audit-sample.md"
    report.write_text("Checked [ac:approved-memory/deploy-active.md]\n", encoding="utf-8")
    code_a, body_a, err_a, _ = _run_entry(["auditor", "--report", str(report), *cfg_args])
    assert code_a == EXIT_OK
    assert err_a == ""
    assert body_a["role"] == "auditor"
    assert body_a["payload"]["citations"] == ["approved-memory/deploy-active.md"]


def test_workflow_cli_usage_errors_all_exit_64(indexed_project, tmp_path: Path) -> None:
    _with_ranker(indexed_project)
    cfg_args = [
        "--config-dir", str(indexed_project.config_dir),
        "--local-config", str(indexed_project.local_config),
    ]
    plain_report = tmp_path / "plain.md"
    plain_report.write_text("# No citations\n", encoding="utf-8")
    cases = [
        [],
        ["--help"],
        ["-h"],
        ["explorer", "--help"],
        ["unknown-role", "--text", "hi"],
        ["explorer"],  # missing required --text
        ["builder"],  # missing required --doc
        ["auditor"],  # missing required --report
        ["sentinel"],
        ["sentinel", "--anything", "foo"],
        [
            "explorer",
            "--text", "reviewable commits",
            "--cwd", str(indexed_project.repo_dirs["alpha"]),
            "--project", indexed_project.project_ids["alpha"],
            *cfg_args,
        ],
        # Mutually exclusive --project + --cwd must fail with exit 64 even if config is missing
        [
            "explorer",
            "--text", "hello",
            "--project", "any",
            "--cwd", "/Users/example/repo",
            "--local-config", str(tmp_path / "absent.yaml"),
        ],
        # Mutually exclusive --project + --cwd must fail with exit 64 even for 0-citation auditor report
        [
            "auditor",
            "--report", str(plain_report),
            "--project", "any",
            "--cwd", "/Users/example/repo",
        ],
        # Invalid --scope must fail with exit 64 even for 0-citation auditor report
        ["auditor", "--report", str(plain_report), "--scope", "invalid"],
        # Out-of-range --limit and empty --text/--project must fail with exit 64 at parse time
        ["explorer", "--text", "hello", "--limit", "0"],
        ["explorer", "--text", "hello", "--limit", "21"],
        ["explorer", "--text", "   "],
        ["explorer", "--text", "hello", "--project", ""],
    ]
    for argv in cases:
        code, body, err, out_lines = _run_entry(argv)
        assert code == EXIT_USAGE_ERROR, f"argv={argv} got exit {code}"
        assert len(out_lines) == 1
        assert body["ok"] is False
        assert body["payload"]["error"]["code"] == "USAGE_ERROR"
        assert err.startswith("USAGE_ERROR:")
        assert len(err.splitlines()) == 1


def test_workflow_cli_config_and_resource_exit_codes_distinct_from_main_cli(
    indexed_project, tmp_path: Path
) -> None:
    _with_ranker(indexed_project)
    missing_local = tmp_path / "missing-local.yaml"

    # workflow subcommand maps ConfigError -> exit 4
    code_wf, body_wf, err_wf, _ = _run_entry(
        [
            "explorer",
            "--text", "reviewable commits",
            "--config-dir", str(indexed_project.config_dir),
            "--local-config", str(missing_local),
        ]
    )
    assert code_wf == EXIT_CONFIG_ERROR
    assert body_wf["ok"] is False
    assert err_wf.startswith("CONFIG_ERROR:")
    assert str(tmp_path) not in err_wf

    # missing report -> exit 2
    code_res, body_res, err_res, _ = _run_entry(
        [
            "auditor",
            "--report", str(tmp_path / "absent.md"),
            "--config-dir", str(indexed_project.config_dir),
            "--local-config", str(indexed_project.local_config),
        ]
    )
    assert code_res == EXIT_RESOURCE_UNAVAILABLE
    assert body_res["ok"] is False
    assert err_res.startswith("SOURCE_UNAVAILABLE:")

    # Existing main CLI `search` still maps ConfigError -> exit 2 (unchanged)
    rc_main = main(
        [
            "search",
            "reviewable commits",
            "--config-dir", str(indexed_project.config_dir),
            "--local-config", str(missing_local),
        ]
    )
    assert rc_main == 2
