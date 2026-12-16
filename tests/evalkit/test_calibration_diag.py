"""BDD acceptance tests for read-only calibration auto_hint diagnostics and holdout guardrails (ACP35_S05_1)."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_context.evalkit.run import _verify_frozen_files
from tests.evalkit.test_freeze import _case, _freeze, _row
from tests.evalkit.test_run import _prepare
from tests.query.conftest import SHIPPED_CONFIG, IndexedProject, clock, indexed_project  # noqa: F401

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DIAG_SCRIPT = _REPO_ROOT / "scripts" / "calibration_autohint_diag.py"


def _record_data_source(case_id: str, test_id: str, mode: str, detail: str) -> None:
    """Append a BDD data-source audit record to $AC_RUN_DIR/data-sources.jsonl when running under ac_trace."""
    run_dir = os.environ.get("AC_RUN_DIR", "").strip()
    if not run_dir:
        return
    out_path = Path(run_dir) / "data-sources.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    record = {"case": case_id, "test": test_id, "mode": mode, "detail": detail}
    with out_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _snapshot_frozen_tree(root: Path) -> dict[str, dict[str, Any]]:
    """Capture directory modes and file modes + SHA-256 digests under a frozen dataset."""
    dirs: dict[str, int] = {".": stat.S_IMODE(root.stat().st_mode)}
    files: dict[str, tuple[int, str]] = {}
    for entry in sorted(root.rglob("*")):
        rel = entry.relative_to(root).as_posix()
        mode = stat.S_IMODE(entry.stat().st_mode)
        if entry.is_dir():
            dirs[rel] = mode
        elif entry.is_file():
            digest = hashlib.sha256(entry.read_bytes()).hexdigest()
            files[rel] = (mode, digest)
    return {"dirs": dirs, "files": files}


def _cli_env() -> dict[str, str]:
    env = os.environ.copy()
    src_dir = str(_REPO_ROOT / "src")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing}" if existing else src_dir
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _run_diag_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(_DIAG_SCRIPT), *args],
        cwd=_REPO_ROOT,
        env=_cli_env(),
        capture_output=True,
        text=True,
        check=False,
    )


def _assert_no_leaks(text: str, forbidden_substrings: tuple[str, ...]) -> None:
    for secret in forbidden_substrings:
        assert secret not in text, f"unexpected secret/path leak found in output: {secret!r}"


def test_ACP35_S05_1_calibration_autohint_diag_is_readonly_enforces_holdout_guardrails_and_diagnoses_misses(
    indexed_project: IndexedProject,
    tmp_path: Path,
    clock,
) -> None:
    _record_data_source(
        "ACP35_S05_1",
        "tests.evalkit.test_calibration_diag::test_ACP35_S05_1_calibration_autohint_diag_is_readonly_enforces_holdout_guardrails_and_diagnoses_misses",
        "fake",
        "synthetic frozen dataset in tmp_path with calibration CJK/coverage miss cases and holdout partition tested via CLI subprocess",
    )

    proj = indexed_project
    _prepare(proj)
    (proj.config_dir / "auto-hint.yaml").write_bytes((SHIPPED_CONFIG / "auto-hint.yaml").read_bytes())

    proj.add_global_doc("hit-secret.md", "CORPUS_SECRET_HIT_TOKEN unique hit marker CORPUS_SECRET_DOC_BODY_ALPHA.\n")
    proj.add_global_doc("cov-secret.md", "quasar_cov_anchor CORPUS_SECRET_DOC_BODY_BETA.\n")
    proj.add_global_doc("cjk-secret.md", "排程每晚執行備份流程與重試機制 CORPUS_SECRET_DOC_BODY_CJK。\n")

    hit_canonical, _, _ = _row(proj, "approved-memory", "hit-secret.md")
    cov_canonical, _, _ = _row(proj, "approved-memory", "cov-secret.md")
    cjk_canonical, _, _ = _row(proj, "approved-memory", "cjk-secret.md")

    cases = [
        _case(
            id="cal-pos-hit",
            partition="calibration",
            mode="auto",
            prompt="CORPUS_SECRET_HIT_TOKEN",
            baseline_terms=["CORPUS_SECRET_HIT_TOKEN"],
            expected_paths=[hit_canonical],
        ),
        _case(
            id="cal-pos-cov-miss",
            partition="calibration",
            mode="auto",
            prompt="quasar_cov_anchor CORPUS_SECRET_COV_PROMPT extra_noise_one extra_noise_two extra_noise_three",
            baseline_terms=["quasar_cov_anchor"],
            expected_paths=[cov_canonical],
        ),
        _case(
            id="cal-pos-cjk-miss",
            partition="calibration",
            mode="auto",
            prompt="語料機密片語測試 同步",
            baseline_terms=["同步"],
            expected_paths=[cjk_canonical],
        ),
        _case(
            id="cal-neg-clean",
            partition="calibration",
            mode="auto",
            prompt="nonexistent_negative_calibration_token_9911",
            baseline_terms=["nonexistent_negative_calibration_token_9911"],
        ),
        _case(
            id="holdout-secret-case",
            partition="holdout",
            mode="auto",
            prompt="CORPUS_SECRET_HOLDOUT_PROMPT",
            baseline_terms=["CORPUS_SECRET_HOLDOUT_PROMPT"],
            expected_paths=[hit_canonical],
        ),
        _case(
            id="holdout-secret-neg",
            partition="holdout",
            mode="auto",
            prompt="holdout_negative_token_8822",
            baseline_terms=["holdout_negative_token_8822"],
        ),
    ]

    _freeze(proj, tmp_path, clock, cases, out="frozen-ds")
    frozen_dir = tmp_path / "frozen-ds"
    manifest = yaml.safe_load((frozen_dir / "manifest.yaml").read_text(encoding="utf-8"))
    _verify_frozen_files(frozen_dir, manifest)

    before_snapshot = _snapshot_frozen_tree(frozen_dir)
    assert all(mode == 0o700 for mode in before_snapshot["dirs"].values())
    assert all(mode == 0o600 for mode, _ in before_snapshot["files"].values())

    out1 = tmp_path / "diag-out-1" / "report1.json"
    out2 = tmp_path / "diag-out-2" / "report2.json"

    res1 = _run_diag_cli("--frozen", str(frozen_dir), "--out", str(out1))
    # AC-ASSERT: ACP35_S05_1 calibration_autohint_diag runs read-only on calibration, diagnoses coverage/CJK misses and 8.6 gaps without leaking paths or corpus text, and rejects frozen writes or holdout sweeps
    assert res1.returncode == 0, f"diag CLI run 1 failed: {res1.stderr or res1.stdout}"

    res2 = _run_diag_cli("--frozen", str(frozen_dir), "--out", str(out2))
    assert res2.returncode == 0, f"diag CLI run 2 failed: {res2.stderr or res2.stdout}"

    assert stat.S_IMODE(out1.stat().st_mode) == 0o600
    assert stat.S_IMODE(out1.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(out2.stat().st_mode) == 0o600
    assert stat.S_IMODE(out2.parent.stat().st_mode) == 0o700

    raw1 = out1.read_text(encoding="utf-8")
    raw2 = out2.read_text(encoding="utf-8")
    report1 = json.loads(raw1)
    report2 = json.loads(raw2)

    assert isinstance(report1.get("generated_at"), str) and report1["generated_at"]
    assert {k: v for k, v in report1.items() if k != "generated_at"} == {
        k: v for k, v in report2.items() if k != "generated_at"
    }

    assert report1["partition"] == "calibration"
    assert "holdout-secret-case" not in raw1 and "holdout-secret-neg" not in raw1
    assert "holdout-secret-case" not in res1.stdout and "holdout-secret-neg" not in res1.stdout

    ro_checks = report1["readonly_checks"]
    assert ro_checks["uri_immutable"] is True
    assert ro_checks["pragma_query_only"] is True
    assert ro_checks["pragma_temp_store_memory"] is True
    assert ro_checks["frozen_tree_unchanged"] is True

    missed_by_id = {item["case_id"]: item for item in report1["missed_positives"]}
    assert set(missed_by_id) == {"cal-pos-cov-miss", "cal-pos-cjk-miss"}

    cov_item = missed_by_id["cal-pos-cov-miss"]
    cjk_item = missed_by_id["cal-pos-cjk-miss"]
    assert cov_item["primary_cause"] != cjk_item["primary_cause"]
    assert "coverage" in cov_item["primary_cause"]
    assert cjk_item["primary_cause"] == "cjk_query_target_not_in_top_k"

    cov_diag = cov_item["coverage_diagnosis"]
    assert cov_diag["coverage_gram_denominator"] > 0
    assert cov_diag["cjk_gram_count"] == 0
    assert cov_diag["ascii_token_count"] >= 5
    assert 0.0 < cov_diag["observed_coverage"] < cov_diag["min_coverage"]
    assert cov_diag["min_coverage"] == pytest.approx(0.6)
    assert cov_diag["first_reject_reason"] == "coverage"

    cjk_diag = cjk_item["coverage_diagnosis"]
    assert cjk_diag["coverage_gram_denominator"] > 0
    assert cjk_diag["cjk_gram_count"] > 0
    assert cjk_diag["ascii_token_count"] == 0
    assert cjk_diag["observed_coverage"] is None
    assert cjk_diag["min_coverage"] == pytest.approx(0.6)
    assert cjk_diag["first_reject_reason"] in (None, "not_retrieved")
    assert isinstance(cjk_diag["unretrieved_note"], str) and "top-K" in cjk_diag["unretrieved_note"]

    gaps = report1["activation_gaps_8_6"]
    assert "positive_hit_rate_gate" in gaps
    assert gaps["reviewed_shadow_negatives_required"] == 60
    assert gaps["reviewed_shadow_negatives_available"] is None
    assert gaps["reviewed_shadow_negatives_status"] == "not_provided_in_frozen_dataset"
    assert "superseded_rank_pairs" in gaps
    assert gaps["fresh_holdout_required_before_tuning"] is True
    assert gaps["auto_hint_default_off"] is True

    forbidden_leaks = (
        str(tmp_path),
        str(tmp_path.resolve()),
        str(Path.home()),
        "/" + "Users/",
        "/private/",
        "CORPUS_SECRET_HIT_TOKEN",
        "CORPUS_SECRET_COV_PROMPT",
        "語料機密片語測試",
        "CORPUS_SECRET_DOC_BODY_ALPHA",
        "CORPUS_SECRET_DOC_BODY_BETA",
        "CORPUS_SECRET_DOC_BODY_CJK",
        "CORPUS_SECRET_HOLDOUT_PROMPT",
    )
    _assert_no_leaks(raw1, forbidden_leaks)
    _assert_no_leaks(res1.stdout, forbidden_leaks)

    sweep_out = tmp_path / "diag-sweep" / "sweep.json"
    sweep_res = _run_diag_cli(
        "--frozen", str(frozen_dir), "--partition", "calibration", "--sweep-thresholds", "--out", str(sweep_out)
    )
    assert sweep_res.returncode == 0, f"calibration sweep failed: {sweep_res.stderr or sweep_res.stdout}"
    sweep_raw = sweep_out.read_text(encoding="utf-8")
    sweep_report = json.loads(sweep_raw)
    assert sweep_report["partition"] == "calibration"
    assert sweep_report.get("threshold_sweep")
    assert "holdout-secret-case" not in sweep_raw
    _assert_no_leaks(sweep_raw, forbidden_leaks)
    _assert_no_leaks(sweep_res.stdout, forbidden_leaks)

    illegal_direct = frozen_dir / "illegal.json"
    bad_direct = _run_diag_cli("--frozen", str(frozen_dir), "--out", str(illegal_direct))
    assert bad_direct.returncode != 0
    assert not illegal_direct.exists()

    frozen_symlink = tmp_path / "frozen-symlink"
    frozen_symlink.symlink_to(frozen_dir)
    illegal_symlink = frozen_symlink / "illegal_via_symlink.json"
    bad_symlink = _run_diag_cli("--frozen", str(frozen_dir), "--out", str(illegal_symlink))
    assert bad_symlink.returncode != 0
    assert not (frozen_dir / "illegal_via_symlink.json").exists()

    bad_holdout_out = tmp_path / "bad-holdout.json"
    bad_holdout = _run_diag_cli("--frozen", str(frozen_dir), "--partition", "holdout", "--out", str(bad_holdout_out))
    assert bad_holdout.returncode != 0
    assert not bad_holdout_out.exists()

    bad_holdout_sweep_out = tmp_path / "bad-holdout-sweep.json"
    bad_holdout_sweep = _run_diag_cli(
        "--frozen", str(frozen_dir), "--partition", "holdout", "--sweep-thresholds", "--out", str(bad_holdout_sweep_out)
    )
    assert bad_holdout_sweep.returncode != 0
    assert not bad_holdout_sweep_out.exists()

    bad_all_sweep_out = tmp_path / "bad-all-sweep.json"
    bad_all_sweep = _run_diag_cli(
        "--frozen", str(frozen_dir), "--partition", "all", "--sweep-thresholds", "--out", str(bad_all_sweep_out)
    )
    assert bad_all_sweep.returncode != 0
    assert not bad_all_sweep_out.exists()

    _verify_frozen_files(frozen_dir, manifest)
    after_snapshot = _snapshot_frozen_tree(frozen_dir)
    assert after_snapshot == before_snapshot
    assert not any(rel.endswith(("-wal", "-shm", "-journal")) for rel in after_snapshot["files"])


def test_calibration_diag_rejects_hardlink_to_frozen_file_without_corrupting_frozen_dataset(
    indexed_project: IndexedProject,
    tmp_path: Path,
    clock,
) -> None:
    proj = indexed_project
    _prepare(proj)
    (proj.config_dir / "auto-hint.yaml").write_bytes((SHIPPED_CONFIG / "auto-hint.yaml").read_bytes())
    proj.add_global_doc("doc.md", "HARDLINK_GUARD_TOKEN marker.\n")
    canonical, _, _ = _row(proj, "approved-memory", "doc.md")

    cases = [
        _case(
            id="cal-hardlink-check",
            partition="calibration",
            mode="auto",
            prompt="HARDLINK_GUARD_TOKEN",
            baseline_terms=["HARDLINK_GUARD_TOKEN"],
            expected_paths=[canonical],
        ),
    ]
    _freeze(proj, tmp_path, clock, cases, out="frozen-hardlink-ds")
    frozen_dir = tmp_path / "frozen-hardlink-ds"
    manifest_path = frozen_dir / "manifest.yaml"
    manifest_bytes_before = manifest_path.read_bytes()
    manifest_sha_before = hashlib.sha256(manifest_bytes_before).hexdigest()
    manifest = yaml.safe_load(manifest_bytes_before)
    _verify_frozen_files(frozen_dir, manifest)
    before_snapshot = _snapshot_frozen_tree(frozen_dir)

    hardlink_manifest = tmp_path / "outside-hardlink.json"
    os.link(manifest_path, hardlink_manifest)
    bad_manifest = _run_diag_cli("--frozen", str(frozen_dir), "--out", str(hardlink_manifest))
    assert bad_manifest.returncode != 0
    assert "inode" in bad_manifest.stderr

    hardlink_db = tmp_path / "outside-hardlink-db.json"
    os.link(frozen_dir / "index.sqlite3", hardlink_db)
    bad_db = _run_diag_cli("--frozen", str(frozen_dir), "--out", str(hardlink_db))
    assert bad_db.returncode != 0
    assert "inode" in bad_db.stderr

    assert manifest_path.read_bytes() == manifest_bytes_before
    assert hashlib.sha256(manifest_path.read_bytes()).hexdigest() == manifest_sha_before
    _verify_frozen_files(frozen_dir, manifest)
    assert _snapshot_frozen_tree(frozen_dir) == before_snapshot
