"""Adversarial privacy & path-leak tests for ``agent-context workflow`` (M6)."""
from __future__ import annotations

import io
import json
import shutil
from pathlib import Path

from agent_context.workflow_adapter import entry
from agent_context.workflow_adapter.contract import (
    EXIT_CONFIG_ERROR,
    EXIT_OK,
    EXIT_RESOURCE_UNAVAILABLE,
)
from tests.query.conftest import SHIPPED_CONFIG


def _with_ranker(indexed_project):
    ranker_dst = indexed_project.config_dir / "ranker.yaml"
    if not ranker_dst.exists():
        shutil.copy(SHIPPED_CONFIG / "ranker.yaml", ranker_dst)
    return indexed_project


def _assert_clean_output(
    out_text: str, err_text: str, *, tmp_path: Path, expected_code: int, actual_code: int
) -> None:
    assert actual_code == expected_code, f"expected {expected_code}, got {actual_code}; err={err_text!r}"
    lines = out_text.splitlines()
    assert len(lines) == 1, f"expected single-line JSON stdout, got {len(lines)} lines"
    parsed = json.loads(lines[0])
    assert isinstance(parsed, dict)

    # No canonical_path key anywhere in JSON, and no raw absolute host/tmp prefixes in stdout or stderr.
    forbidden_substrings = (
        '"canonical_path"',
        "/Users/",
        str(tmp_path),
        str(tmp_path.resolve()),
        str(Path.home()),
    )
    for stream_name, text in (("stdout", out_text), ("stderr", err_text)):
        for needle in forbidden_substrings:
            assert needle not in text, f"leaked {needle!r} in {stream_name}: {text!r}"


def test_workflow_privacy_across_success_config_missing_report_missing_and_index_unavailable(
    indexed_project, tmp_path: Path
) -> None:
    _with_ranker(indexed_project)
    cfg_args = [
        "--config-dir", str(indexed_project.config_dir),
        "--local-config", str(indexed_project.local_config),
    ]
    report = tmp_path / "ok-report.md"
    report.write_text("See [ac:approved-memory/deploy-active.md]\n", encoding="utf-8")

    # 1. Success scenarios (all 4 roles)
    for argv in (
        ["explorer", "--text", "reviewable commits", *cfg_args],
        ["planner", "--text", "deployment procedure", *cfg_args],
        ["builder", "--doc", "approved-memory/deploy-active.md", *cfg_args],
        ["auditor", "--report", str(report), *cfg_args],
    ):
        out, err = io.StringIO(), io.StringIO()
        code = entry.run(argv, stdout=out, stderr=err)
        _assert_clean_output(
            out.getvalue(), err.getvalue(), tmp_path=tmp_path, expected_code=EXIT_OK, actual_code=code
        )

    # 2. Missing config file (exit 4)
    out, err = io.StringIO(), io.StringIO()
    code = entry.run(
        [
            "explorer",
            "--text", "reviewable commits",
            "--config-dir", str(indexed_project.config_dir),
            "--local-config", str(tmp_path / "missing-local-config.yaml"),
        ],
        stdout=out,
        stderr=err,
    )
    _assert_clean_output(
        out.getvalue(), err.getvalue(), tmp_path=tmp_path, expected_code=EXIT_CONFIG_ERROR, actual_code=code
    )

    # 3. Missing auditor report (exit 2)
    out, err = io.StringIO(), io.StringIO()
    code = entry.run(
        ["auditor", "--report", str(tmp_path / "nonexistent-report.md"), *cfg_args],
        stdout=out,
        stderr=err,
    )
    _assert_clean_output(
        out.getvalue(),
        err.getvalue(),
        tmp_path=tmp_path,
        expected_code=EXIT_RESOURCE_UNAVAILABLE,
        actual_code=code,
    )

    # 4. index_unavailable (remove DB, exit 2)
    indexed_project.config.local.db_path.unlink()
    out, err = io.StringIO(), io.StringIO()
    code = entry.run(["explorer", "--text", "reviewable commits", *cfg_args], stdout=out, stderr=err)
    _assert_clean_output(
        out.getvalue(),
        err.getvalue(),
        tmp_path=tmp_path,
        expected_code=EXIT_RESOURCE_UNAVAILABLE,
        actual_code=code,
    )
