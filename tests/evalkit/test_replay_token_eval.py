"""BDD acceptance tests for offline read-only token evaluation replay CLI (ACTR_S05_1)."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

from agent_context.evalkit.cases import load_cases
from agent_context.evalkit.freeze import freeze_dataset
from agent_context.evalkit.run import _verify_frozen_files, run_eval
from agent_context.evalkit.synthetic import build_synthetic_env
from agent_context.query.snapshot import read_snapshot
from agent_context.runtime.statefiles import SYSTEM_CLOCK
from agent_context.store import sync

_REPO_ROOT = Path(__file__).resolve().parents[2]
_REPLAY_SCRIPT = _REPO_ROOT / "scripts" / "replay_token_eval.py"
_TOTAL_MODE_KEYS = (
    "pre_p0_legacy_spaced",
    "default_legacy_spaced",
    "default_compact_json",
    "range5_compact_json",
    "range5_compact_mode",
)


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


def _build_long_protocol_markdown() -> str:
    """Build a >25k-char multi-section markdown file with one uniquely identifiable target section."""
    sections = [
        "---",
        "name: long-protocol",
        "description: Multi-section protocol specification used to verify full-get truncation vs range-get savings",
        "status: active",
        "verified_on: 2026-12-05",
        "---",
    ]
    for idx in range(1, 25):
        sections.append(f"## Section {idx}")
        if idx == 12:
            sections.append(
                "The quasar bulkhead isolation protocol enforces strict tenant queue isolation "
                "and bounded worker concurrency across shard boundaries."
            )
            sections.append("Target section stays concise so line-range retrieval never hits max_chars.")
        else:
            for line_no in range(1, 21):
                sections.append(
                    f"Routine baseline calibration note {idx:02d}-{line_no:02d}: "
                    "standard routing metadata and health probe intervals remain unchanged across replicas."
                )
    content = "\n".join(sections) + "\n"
    assert len(content) > 25_000
    return content


def _canonical_path_for_relative(db_path: Path, relative_path: str) -> str:
    with read_snapshot(db_path) as (conn, _):
        row = conn.execute(
            "SELECT canonical_path FROM documents WHERE relative_path = ? AND canonical_path IS NOT NULL",
            (relative_path,),
        ).fetchone()
    assert row is not None, f"missing indexed document for {relative_path}"
    return str(row[0])


def _snapshot_frozen_tree(root: Path) -> dict[str, dict[str, Any]]:
    """Capture relative directory modes and file modes + SHA-256 digests under a frozen dataset."""
    dirs: dict[str, int] = {".": root.stat().st_mode & 0o777}
    files: dict[str, tuple[int, str]] = {}
    for entry in sorted(root.rglob("*")):
        rel = entry.relative_to(root).as_posix()
        mode = entry.stat().st_mode & 0o777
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


def test_ACTR_S05_1_readonly_immutable_replay_cli_verifies_zero_truncation_savings_and_frozen_hashes(
    tmp_path: Path,
) -> None:
    _record_data_source(
        "ACTR_S05_1",
        "tests.evalkit.test_replay_token_eval::test_ACTR_S05_1_readonly_immutable_replay_cli_verifies_zero_truncation_savings_and_frozen_hashes",
        "fake",
        "synthetic frozen dataset in tmp_path with >25k-char multi-section doc, holdout baseline result, and replay_token_eval.py CLI subprocess",
    )

    env = build_synthetic_env(tmp_path / "synthetic_env")
    (env.corpus_dir / "long-protocol.md").write_text(_build_long_protocol_markdown(), encoding="utf-8")
    rebuild = sync.rebuild(env.config)
    assert rebuild.outcome == "succeeded"

    long_canonical = _canonical_path_for_relative(env.config.local.db_path, "long-protocol.md")
    cases_payload = yaml.safe_load(env.cases_path.read_text(encoding="utf-8"))
    cases_payload["cases"].append(
        {
            "id": "hold-manual-pos-long-protocol",
            "partition": "holdout",
            "mode": "manual",
            "prompt": "quasar bulkhead isolation protocol",
            "baseline_terms": ["quasar"],
            "expected_paths": [long_canonical],
        }
    )
    env.cases_path.write_text(
        yaml.safe_dump(cases_payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    load_cases(env.cases_path)

    frozen_dir = tmp_path / "frozen-v2"
    freeze_dataset(
        env.config,
        env.config_dir,
        env.local_config_path,
        env.cases_path,
        frozen_dir,
        clock=SYSTEM_CLOCK,
    )

    eval_work = tmp_path / "eval_work"
    eval_work.mkdir(parents=True, exist_ok=True)
    run_eval(frozen_dir, partition="holdout", workdir=eval_work, modes=("manual", "auto"))

    manifest = yaml.safe_load((frozen_dir / "manifest.yaml").read_bytes())
    _verify_frozen_files(frozen_dir, manifest)
    before_snapshot = _snapshot_frozen_tree(frozen_dir)
    assert all(mode == 0o700 for mode in before_snapshot["dirs"].values())
    assert all(mode == 0o600 for mode, _ in before_snapshot["files"].values())

    report_path_1 = tmp_path / "replay" / "report-1.json"
    report_path_2 = tmp_path / "replay" / "report-2.json"
    report_path_1.parent.mkdir(parents=True, exist_ok=True)

    # AC-ASSERT: ACTR_S05_1 replay CLI executes cleanly twice in read-only immutable mode
    completed_1 = subprocess.run(
        [
            sys.executable,
            "-B",
            str(_REPLAY_SCRIPT),
            "--frozen",
            str(frozen_dir),
            "--out",
            str(report_path_1),
        ],
        cwd=_REPO_ROOT,
        env=_cli_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed_1.returncode == 0, f"replay CLI run 1 failed: {completed_1.stderr or completed_1.stdout}"

    completed_2 = subprocess.run(
        [
            sys.executable,
            "-B",
            str(_REPLAY_SCRIPT),
            "--frozen",
            str(frozen_dir),
            "--out",
            str(report_path_2),
        ],
        cwd=_REPO_ROOT,
        env=_cli_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed_2.returncode == 0, f"replay CLI run 2 failed: {completed_2.stderr or completed_2.stdout}"

    report_1 = json.loads(report_path_1.read_text(encoding="utf-8"))
    report_2 = json.loads(report_path_2.read_text(encoding="utf-8"))

    # AC-ASSERT: ACTR_S05_1 report confirms immutable read-only SQLite mode, 0 range-get truncations, protocol invariants, and holdout recall gate
    assert report_1["verification_passed"] is True
    assert report_1["tokens_available"] is True
    assert report_1["connection_mode"] == "mode=ro&immutable=1"
    assert report_1["query_only"] is True
    assert report_1["manual_positives_total"] >= 1
    assert report_1["manual_positives_hit_at_5"] == report_1["manual_positives_total"]
    assert report_1["default_get_truncations"] >= 1
    assert report_1["range5_get_truncations"] == 0

    protocol = report_1["protocol_checks"]
    assert protocol["all_passed"] is True
    assert protocol["missed_positive_violations"] == 0
    assert protocol["stale_violations"] == 0
    assert protocol["candidate_range5_truncations"] == 0
    assert protocol["empty_segment_violations"] == 0
    assert protocol["generation_mismatch_violations"] == 0
    assert report_1["holdout_recall_gate"]["status"] == "pass"

    # AC-ASSERT: ACTR_S05_1 chars, bytes, and tokens strictly decrease across legacy -> compact JSON -> range5 -> compact mode
    chars = report_1["totals"]["chars"]
    bytes_totals = report_1["totals"]["bytes"]
    tokens = report_1["totals"]["tokens"]
    assert all(key in chars for key in _TOTAL_MODE_KEYS)
    assert all(key in bytes_totals for key in _TOTAL_MODE_KEYS)
    assert all(key in tokens for key in _TOTAL_MODE_KEYS)
    assert chars["pre_p0_legacy_spaced"] < chars["default_legacy_spaced"]
    assert bytes_totals["pre_p0_legacy_spaced"] < bytes_totals["default_legacy_spaced"]
    assert tokens["pre_p0_legacy_spaced"] < tokens["default_legacy_spaced"]
    assert (
        chars["range5_compact_mode"]
        < chars["range5_compact_json"]
        < chars["default_compact_json"]
        < chars["default_legacy_spaced"]
    )
    assert (
        bytes_totals["range5_compact_mode"]
        < bytes_totals["range5_compact_json"]
        < bytes_totals["default_compact_json"]
        < bytes_totals["default_legacy_spaced"]
    )
    assert (
        tokens["range5_compact_mode"]
        < tokens["range5_compact_json"]
        < tokens["default_compact_json"]
        < tokens["default_legacy_spaced"]
    )
    assert report_1["p0_diagnostic_overhead"]["chars"] > 0
    assert report_1["p0_diagnostic_overhead"]["tokens"] > 0
    assert (
        report_1["savings_ratio_vs_pre_p0_legacy"]["tokens"]["range5_compact_mode"]
        > report_1["savings_ratio_vs_pre_p0_legacy"]["tokens"]["range5_compact_json"]
        > 0
    )

    # AC-ASSERT: ACTR_S05_1 repeated replay executions produce identical results aside from run_at timestamp
    assert {k: v for k, v in report_1.items() if k != "run_at"} == {
        k: v for k, v in report_2.items() if k != "run_at"
    }

    # AC-ASSERT: ACTR_S05_1 frozen dataset hashes, permissions, and file list are completely unchanged with no -wal/-shm sidecars
    _verify_frozen_files(frozen_dir, manifest)
    after_snapshot = _snapshot_frozen_tree(frozen_dir)
    assert after_snapshot == before_snapshot
    assert not any(rel.endswith(("-wal", "-shm")) for rel in after_snapshot["files"])

    # AC-ASSERT: ACTR_S05_1 CLI rejects --out pointing inside frozen dataset without modifying frozen files
    illegal_out = frozen_dir / "illegal.json"
    illegal_run = subprocess.run(
        [
            sys.executable,
            "-B",
            str(_REPLAY_SCRIPT),
            "--frozen",
            str(frozen_dir),
            "--out",
            str(illegal_out),
        ],
        cwd=_REPO_ROOT,
        env=_cli_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert illegal_run.returncode != 0
    assert not illegal_out.exists()
    _verify_frozen_files(frozen_dir, manifest)
    assert _snapshot_frozen_tree(frozen_dir) == before_snapshot


def test_replay_cli_exits_nonzero_when_holdout_recall_drops_over_5pp(tmp_path: Path) -> None:
    env = build_synthetic_env(tmp_path / "synthetic_env")
    existing_canonical = _canonical_path_for_relative(env.config.local.db_path, "cache-current.md")

    cases_payload = yaml.safe_load(env.cases_path.read_text(encoding="utf-8"))
    cases_payload["cases"].append(
        {
            "id": "hold-manual-pos-unmatchable",
            "partition": "holdout",
            "mode": "manual",
            "prompt": "nonexistentzxqvtoken987654",
            "baseline_terms": ["nonexistentzxqvtoken987654"],
            "expected_paths": [existing_canonical],
        }
    )
    env.cases_path.write_text(
        yaml.safe_dump(cases_payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    load_cases(env.cases_path)

    frozen_dir = tmp_path / "frozen-drop"
    freeze_dataset(
        env.config,
        env.config_dir,
        env.local_config_path,
        env.cases_path,
        frozen_dir,
        clock=SYSTEM_CLOCK,
    )

    manifest = yaml.safe_load((frozen_dir / "manifest.yaml").read_bytes())
    _verify_frozen_files(frozen_dir, manifest)
    before_snapshot = _snapshot_frozen_tree(frozen_dir)

    baseline_path = tmp_path / "baseline-holdout.json"
    baseline_path.write_text(
        json.dumps(
            {
                "partition": "holdout",
                "metrics": {
                    "new_search": {
                        "group_recall@5": 1.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    out_path = tmp_path / "replay" / "drop-report.json"
    completed = subprocess.run(
        [
            sys.executable,
            "-B",
            str(_REPLAY_SCRIPT),
            "--frozen",
            str(frozen_dir),
            "--baseline-holdout",
            str(baseline_path),
            "--out",
            str(out_path),
        ],
        cwd=_REPO_ROOT,
        env=_cli_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1, f"expected exit code 1, got {completed.returncode}: {completed.stderr or completed.stdout}"

    report = json.loads(out_path.read_text(encoding="utf-8"))
    assert report["partitions"]["holdout"]["metrics"]["group_recall@5"] <= 0.80
    assert report["holdout_recall_gate"]["status"] == "fail"
    assert report["holdout_recall_gate"]["observed"] > 0.05
    assert report["verification_passed"] is False

    _verify_frozen_files(frozen_dir, manifest)
    assert _snapshot_frozen_tree(frozen_dir) == before_snapshot


def _run_replay_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(_REPLAY_SCRIPT), *args],
        cwd=_REPO_ROOT,
        env=_cli_env(),
        capture_output=True,
        text=True,
        check=False,
    )


def test_replay_cli_exits_nonzero_when_calibration_positive_misses_top5(tmp_path: Path) -> None:
    env = build_synthetic_env(tmp_path / "synthetic_env")
    existing_canonical = _canonical_path_for_relative(env.config.local.db_path, "cache-current.md")

    cases_payload = yaml.safe_load(env.cases_path.read_text(encoding="utf-8"))
    cases_payload["cases"].append(
        {
            "id": "cal-manual-pos-unmatchable",
            "partition": "calibration",
            "mode": "manual",
            "prompt": "nonexistentcalibrationtoken765432",
            "baseline_terms": ["nonexistentcalibrationtoken765432"],
            "expected_paths": [existing_canonical],
        }
    )
    env.cases_path.write_text(
        yaml.safe_dump(cases_payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    load_cases(env.cases_path)

    frozen_dir = tmp_path / "frozen-cal-miss"
    freeze_dataset(
        env.config,
        env.config_dir,
        env.local_config_path,
        env.cases_path,
        frozen_dir,
        clock=SYSTEM_CLOCK,
    )
    eval_work = tmp_path / "eval_work"
    eval_work.mkdir(parents=True, exist_ok=True)
    run_eval(frozen_dir, partition="holdout", workdir=eval_work, modes=("manual", "auto"))

    out_path = tmp_path / "replay" / "cal-miss-report.json"
    completed = _run_replay_cli(["--frozen", str(frozen_dir), "--out", str(out_path)])
    assert completed.returncode == 1, f"expected exit code 1, got {completed.returncode}: {completed.stderr or completed.stdout}"

    report = json.loads(out_path.read_text(encoding="utf-8"))
    assert report["holdout_recall_gate"]["status"] == "pass"
    assert report["protocol_checks"]["missed_positive_violations"] == 1
    assert report["protocol_checks"]["all_passed"] is False
    assert report["verification_passed"] is False


def test_replay_cli_exits_nonzero_when_holdout_baseline_is_missing(tmp_path: Path) -> None:
    env = build_synthetic_env(tmp_path / "synthetic_env")
    frozen_dir = tmp_path / "frozen-no-baseline"
    freeze_dataset(
        env.config,
        env.config_dir,
        env.local_config_path,
        env.cases_path,
        frozen_dir,
        clock=SYSTEM_CLOCK,
    )

    out_path = tmp_path / "replay" / "no-baseline-report.json"
    completed = _run_replay_cli(["--frozen", str(frozen_dir), "--out", str(out_path)])
    assert completed.returncode == 1, f"expected exit code 1, got {completed.returncode}: {completed.stderr or completed.stdout}"

    report = json.loads(out_path.read_text(encoding="utf-8"))
    assert report["protocol_checks"]["all_passed"] is True
    assert report["holdout_recall_gate"]["status"] == "n/a"
    assert report["verification_passed"] is False


def test_replay_cli_exits_nonzero_when_non_target_candidate_truncates(tmp_path: Path) -> None:
    env = build_synthetic_env(tmp_path / "synthetic_env")
    (env.corpus_dir / "quasarnebula-target.md").write_text(
        "\n".join(
            [
                "---",
                "name: quasarnebula",
                "description: Concise quasarnebula reference protocol",
                "status: active",
                "verified_on: 2026-12-05",
                "---",
                "# quasarnebula",
                "The quasarnebula protocol routes quasarnebula requests cleanly.",
                "Short quasarnebula summary stays well under max_chars.",
                "",
            ]
        ),
        encoding="utf-8",
    )
    decoy_paragraph = "quasarnebula " + ("fillerword " * 2000)
    assert len(decoy_paragraph) > 22_000
    (env.corpus_dir / "quasarnebula-decoy.md").write_text(
        "\n".join(
            [
                "---",
                "name: decoy-notes",
                "description: Unrelated long single-paragraph decoy document",
                "status: active",
                "verified_on: 2026-12-05",
                "---",
                decoy_paragraph,
                "",
            ]
        ),
        encoding="utf-8",
    )
    rebuild = sync.rebuild(env.config)
    assert rebuild.outcome == "succeeded"

    target_canonical = _canonical_path_for_relative(env.config.local.db_path, "quasarnebula-target.md")
    cases_payload = yaml.safe_load(env.cases_path.read_text(encoding="utf-8"))
    cases_payload["cases"].append(
        {
            "id": "hold-manual-pos-quasarnebula",
            "partition": "holdout",
            "mode": "manual",
            "prompt": "quasarnebula",
            "baseline_terms": ["quasarnebula"],
            "expected_paths": [target_canonical],
        }
    )
    env.cases_path.write_text(
        yaml.safe_dump(cases_payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    load_cases(env.cases_path)

    frozen_dir = tmp_path / "frozen-decoy-trunc"
    freeze_dataset(
        env.config,
        env.config_dir,
        env.local_config_path,
        env.cases_path,
        frozen_dir,
        clock=SYSTEM_CLOCK,
    )
    eval_work = tmp_path / "eval_work"
    eval_work.mkdir(parents=True, exist_ok=True)
    run_eval(frozen_dir, partition="holdout", workdir=eval_work, modes=("manual", "auto"))

    out_path = tmp_path / "replay" / "decoy-trunc-report.json"
    completed = _run_replay_cli(["--frozen", str(frozen_dir), "--out", str(out_path)])
    assert completed.returncode == 1, f"expected exit code 1, got {completed.returncode}: {completed.stderr or completed.stdout}"

    report = json.loads(out_path.read_text(encoding="utf-8"))
    assert report["manual_positives_hit_at_5"] == report["manual_positives_total"]
    assert report["range5_get_truncations"] == 0
    assert report["protocol_checks"]["candidate_range5_truncations"] >= 1
    assert report["protocol_checks"]["all_passed"] is False
    assert report["verification_passed"] is False


def test_replay_cli_reference_baseline_comparison_matches_and_detects_mismatch(tmp_path: Path) -> None:
    env = build_synthetic_env(tmp_path / "synthetic_env")
    frozen_dir = tmp_path / "frozen-ref"
    freeze_dataset(
        env.config,
        env.config_dir,
        env.local_config_path,
        env.cases_path,
        frozen_dir,
        clock=SYSTEM_CLOCK,
    )
    eval_work = tmp_path / "eval_work"
    eval_work.mkdir(parents=True, exist_ok=True)
    run_eval(frozen_dir, partition="holdout", workdir=eval_work, modes=("manual", "auto"))

    baseline_report_path = tmp_path / "replay" / "base-report.json"
    baseline_run = _run_replay_cli(["--frozen", str(frozen_dir), "--out", str(baseline_report_path)])
    assert baseline_run.returncode == 0, baseline_run.stderr or baseline_run.stdout
    baseline_report = json.loads(baseline_report_path.read_text(encoding="utf-8"))
    actual_pre_p0_chars = baseline_report["totals"]["chars"]["pre_p0_legacy_spaced"]
    actual_pre_p0_tokens = baseline_report["totals"]["tokens"]["pre_p0_legacy_spaced"]

    match_report_path = tmp_path / "replay" / "match-report.json"
    match_run = _run_replay_cli(
        [
            "--frozen",
            str(frozen_dir),
            "--out",
            str(match_report_path),
            "--reference-chars",
            str(actual_pre_p0_chars),
            "--reference-tokens",
            str(actual_pre_p0_tokens),
        ]
    )
    assert match_run.returncode == 0, match_run.stderr or match_run.stdout
    match_report = json.loads(match_report_path.read_text(encoding="utf-8"))
    assert match_report["reference_baseline_comparison"]["matches_reference"] is True
    assert match_report["verification_passed"] is True

    mismatch_report_path = tmp_path / "replay" / "mismatch-report.json"
    mismatch_run = _run_replay_cli(
        [
            "--frozen",
            str(frozen_dir),
            "--out",
            str(mismatch_report_path),
            "--reference-chars",
            str(actual_pre_p0_chars),
            "--reference-tokens",
            "999999",
        ]
    )
    assert mismatch_run.returncode == 1, f"expected exit code 1, got {mismatch_run.returncode}"
    mismatch_report = json.loads(mismatch_report_path.read_text(encoding="utf-8"))
    assert mismatch_report["reference_baseline_comparison"]["matches_reference"] is False
    assert mismatch_report["verification_passed"] is False


def test_replay_cli_requires_offline_tokenizer_unless_allow_no_tokens(tmp_path: Path) -> None:
    env = build_synthetic_env(tmp_path / "synthetic_env")
    frozen_dir = tmp_path / "frozen-no-tok"
    freeze_dataset(
        env.config,
        env.config_dir,
        env.local_config_path,
        env.cases_path,
        frozen_dir,
        clock=SYSTEM_CLOCK,
    )
    eval_work = tmp_path / "eval_work"
    eval_work.mkdir(parents=True, exist_ok=True)
    run_eval(frozen_dir, partition="holdout", workdir=eval_work, modes=("manual", "auto"))

    empty_cache = tmp_path / "empty-tiktoken-cache"
    empty_cache.mkdir(parents=True, exist_ok=True)
    offline_env = _cli_env()
    offline_env["TIKTOKEN_CACHE_DIR"] = str(empty_cache)
    offline_env.pop("DATA_GYM_CACHE_DIR", None)

    fail_report_path = tmp_path / "replay" / "no-tok-fail.json"
    fail_run = subprocess.run(
        [sys.executable, "-B", str(_REPLAY_SCRIPT), "--frozen", str(frozen_dir), "--out", str(fail_report_path)],
        cwd=_REPO_ROOT,
        env=offline_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert fail_run.returncode == 1
    assert "offline o200k_base tokenizer unavailable" in fail_run.stderr
    assert not fail_report_path.exists()
    assert list(empty_cache.iterdir()) == []

    allow_report_path = tmp_path / "replay" / "no-tok-allow.json"
    allow_run = subprocess.run(
        [
            sys.executable,
            "-B",
            str(_REPLAY_SCRIPT),
            "--frozen",
            str(frozen_dir),
            "--out",
            str(allow_report_path),
            "--allow-no-tokens",
        ],
        cwd=_REPO_ROOT,
        env=offline_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert allow_run.returncode == 0, allow_run.stderr or allow_run.stdout
    allow_report = json.loads(allow_report_path.read_text(encoding="utf-8"))
    assert allow_report["tokens_available"] is False
    assert allow_report["totals"]["tokens"] is None
    assert allow_report["verification_passed"] is True
