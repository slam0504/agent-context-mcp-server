"""Tests for local frozen dataset permission and integrity checks (Stage C M2)."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_context.evalkit.localcheck import check_local_dataset

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "check_local_dataset.py"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_case(
    case_id: str,
    *,
    partition: str = "calibration",
    mode: str = "manual",
    positive: bool = True,
    rank_constraints: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    return {
        "id": case_id,
        "partition": partition,
        "prompt": f"query for {case_id}",
        "baseline_terms": ["term"],
        "mode": mode,
        "expected_content_groups": [f"cg-{case_id}"] if positive else [],
        "must_not_return": [],
        "must_not_inject": [],
        "rank_constraints": rank_constraints or [],
        "project_context": {"source": "none", "project_ids": [], "trusted": False},
    }


def _default_cases(
    *,
    positives: int = 20,
    auto_negatives: int = 10,
    include_rank_constraint: bool = True,
    omit_pair: tuple[str, str] | None = None,
    extra_cases: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    # Guarantee coverage of all 4 (partition, mode) pairs using positives (unless omitted).
    required_pairs = [
        ("calibration", "manual"),
        ("calibration", "auto"),
        ("holdout", "manual"),
        ("holdout", "auto"),
    ]
    active_pairs = [p for p in required_pairs if p != omit_pair]
    idx = 0
    for part, mode in active_pairs:
        if len(cases) >= positives:
            break
        constraints = (
            [{"before": "cg-pos-0", "after": "cg-other"}]
            if (include_rank_constraint and idx == 0)
            else []
        )
        cases.append(
            _make_case(
                f"pos-{idx}",
                partition=part,
                mode=mode,
                positive=True,
                rank_constraints=constraints,
            )
        )
        idx += 1

    fallback_pairs = active_pairs or [("calibration", "manual")]
    while len(cases) < positives:
        part, mode = fallback_pairs[idx % len(fallback_pairs)]
        constraints = (
            [{"before": "cg-pos-0", "after": "cg-other"}]
            if (include_rank_constraint and idx == 0)
            else []
        )
        cases.append(
            _make_case(
                f"pos-{idx}",
                partition=part,
                mode=mode,
                positive=True,
                rank_constraints=constraints,
            )
        )
        idx += 1

    neg_partitions = [p for p in ("calibration", "holdout") if (p, "auto") != omit_pair]
    if neg_partitions:
        for n in range(auto_negatives):
            part = neg_partitions[n % len(neg_partitions)]
            cases.append(
                _make_case(
                    f"auto-neg-{n}",
                    partition=part,
                    mode="auto",
                    positive=False,
                )
            )
    else:
        # Fallback if both (calibration, auto) and (holdout, auto) were omitted (never happens for single omit_pair).
        for n in range(auto_negatives):
            cases.append(
                _make_case(
                    f"auto-neg-{n}",
                    partition="calibration",
                    mode="auto",
                    positive=False,
                )
            )

    if extra_cases:
        cases.extend(extra_cases)
    return cases


def _apply_strict_permissions(root: Path) -> None:
    os.chmod(root, 0o700)
    for node in sorted(root.rglob("*")):
        os.chmod(node, 0o700 if node.is_dir() else 0o600)


def _rebuild_manifest(dataset_dir: Path, case_count: int) -> None:
    files = {
        p.relative_to(dataset_dir).as_posix(): _sha256_bytes(p.read_bytes())
        for p in sorted(dataset_dir.rglob("*"))
        if p.is_file()
        and p.relative_to(dataset_dir).parts[0] not in ("raw", "results")
        and p.relative_to(dataset_dir) != Path("manifest.yaml")
    }
    manifest = {
        "dataset_version": dataset_dir.name,
        "created_at": "2026-12-01T00:00:00+00:00",
        "scored_at": "2026-12-01T00:00:00+00:00",
        "git_commit": None,
        "schema_version": 1,
        "index_generation": 1,
        "last_clean_generation": 1,
        "ranker_version": "r1-test",
        "canonical_root_ids": ["approved-memory"],
        "source_snapshot_hash": "0" * 64,
        "documents": 1,
        "raw_mismatches": [],
        "files": files,
        "case_count": case_count,
        "cases_draft_sha256": "1" * 64,
    }
    (dataset_dir / "manifest.yaml").write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _build_valid_dataset(
    dataset_dir: Path,
    *,
    cases: list[dict[str, Any]] | None = None,
    with_raw: bool = True,
    with_results: bool = False,
) -> Path:
    case_list = cases if cases is not None else _default_cases()
    dataset_dir.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(dataset_dir / "index.sqlite3")
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
        conn.commit()
    finally:
        conn.close()

    cfg = dataset_dir / "config"
    cfg.mkdir(exist_ok=True)
    for name in (
        "source-policies.yaml",
        "metadata-overrides.yaml",
        "ranker.yaml",
        "auto-hint.yaml",
        "sources.local.yaml",
    ):
        (cfg / name).write_text(f"# {name}\n", encoding="utf-8")

    (dataset_dir / "cases.yaml").write_text(
        yaml.safe_dump({"cases": case_list}, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    if with_raw:
        raw_file = dataset_dir / "raw" / "root1" / "doc.md"
        raw_file.parent.mkdir(parents=True, exist_ok=True)
        raw_file.write_text("# frozen raw doc\n", encoding="utf-8")

    if with_results:
        res_file = dataset_dir / "results" / "run.json"
        res_file.parent.mkdir(parents=True, exist_ok=True)
        res_file.write_text("{}\n", encoding="utf-8")

    _rebuild_manifest(dataset_dir, len(case_list))
    _apply_strict_permissions(dataset_dir)
    return dataset_dir


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    src = str(REPO_ROOT / "src")
    env["PYTHONPATH"] = f"{src}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=30,
    )


def _init_git_repo(repo_dir: Path, *, gitignore: str | None = "eval/local/\n") -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True, text=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        text=True,
    )
    if gitignore is not None:
        (repo_dir / ".gitignore").write_text(gitignore, encoding="utf-8")
        subprocess.run(["git", "add", ".gitignore"], cwd=repo_dir, check=True, capture_output=True, text=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True, text=True)


def _build_git_dataset(
    root: Path,
    *,
    dataset_name: str = "ds",
    gitignore: str | None = "eval/local/\n",
    cases: list[dict[str, Any]] | None = None,
    with_raw: bool = True,
    with_results: bool = False,
) -> tuple[Path, Path]:
    repo_dir = root / "repo"
    _init_git_repo(repo_dir, gitignore=gitignore)
    ds = _build_valid_dataset(
        repo_dir / "eval" / "local" / dataset_name,
        cases=cases,
        with_raw=with_raw,
        with_results=with_results,
    )
    return repo_dir, ds


def test_valid_dataset_passes_with_raw_and_results(tmp_path: Path) -> None:
    repo, ds = _build_git_dataset(tmp_path, with_raw=True, with_results=True)
    report = check_local_dataset(ds)
    assert report.passed is True, report.errors
    assert report.errors == []
    assert report.stats["positive_cases"] == 20
    assert report.stats["auto_negative_cases"] == 10
    assert report.stats["rank_constraints"] == 1
    assert report.stats["total_cases"] == 30
    assert report.stats["git_checked"] is True
    assert report.stats["git_repo_root"] == str(repo.resolve())


def test_directory_permission_not_0700_fails(tmp_path: Path) -> None:
    repo, ds = _build_git_dataset(tmp_path)
    os.chmod(ds / "config", 0o755)
    report = check_local_dataset(ds, repo_root=repo)
    assert report.passed is False
    assert any("0700" in err and "config" in err for err in report.errors)

    os.chmod(ds / "config", 0o700)
    os.chmod(ds, 0o750)
    report_root = check_local_dataset(ds, repo_root=repo)
    assert report_root.passed is False
    assert any("0700" in err for err in report_root.errors)


def test_file_permission_not_0600_fails(tmp_path: Path) -> None:
    repo, ds = _build_git_dataset(tmp_path)
    os.chmod(ds / "cases.yaml", 0o644)
    report = check_local_dataset(ds, repo_root=repo)
    assert report.passed is False
    assert any("0600" in err and "cases.yaml" in err for err in report.errors)


@pytest.mark.parametrize("missing", ["manifest.yaml", "cases.yaml", "index.sqlite3", "config"])
def test_missing_required_entry_fails(tmp_path: Path, missing: str) -> None:
    repo, ds = _build_git_dataset(tmp_path)
    target = ds / missing
    if target.is_dir():
        for child in target.iterdir():
            child.unlink()
        target.rmdir()
    else:
        target.unlink()
    report = check_local_dataset(ds, repo_root=repo)
    assert report.passed is False
    assert any(missing in err for err in report.errors)


def test_insufficient_positive_cases_fails(tmp_path: Path) -> None:
    cases = _default_cases(positives=19, auto_negatives=10)
    repo, ds = _build_git_dataset(tmp_path, cases=cases)
    report = check_local_dataset(ds, repo_root=repo)
    assert report.passed is False
    assert any("positive" in err.lower() for err in report.errors)

    report_relaxed = check_local_dataset(ds, min_positive=19, repo_root=repo)
    assert report_relaxed.passed is True, report_relaxed.errors
    assert report_relaxed.stats["git_checked"] is True


def test_insufficient_auto_negative_cases_fails_and_manual_negative_does_not_count(tmp_path: Path) -> None:
    cases = _default_cases(
        positives=20,
        auto_negatives=9,
        extra_cases=[_make_case("manual-neg", partition="calibration", mode="manual", positive=False)],
    )
    repo, ds = _build_git_dataset(tmp_path, cases=cases)
    report = check_local_dataset(ds, repo_root=repo)
    assert report.passed is False
    assert report.stats["auto_negative_cases"] == 9
    assert any("auto" in err.lower() and "negative" in err.lower() for err in report.errors)


@pytest.mark.parametrize(
    ("omit_partition", "omit_mode"),
    [
        ("calibration", "manual"),
        ("calibration", "auto"),
        ("holdout", "manual"),
        ("holdout", "auto"),
    ],
)
def test_missing_partition_mode_coverage_fails(
    tmp_path: Path, omit_partition: str, omit_mode: str
) -> None:
    cases = _default_cases(positives=20, auto_negatives=10, omit_pair=(omit_partition, omit_mode))
    repo, ds = _build_git_dataset(tmp_path, cases=cases)
    report = check_local_dataset(ds, repo_root=repo)
    assert report.passed is False
    assert any(omit_partition in err and omit_mode in err for err in report.errors)


def test_missing_rank_constraints_fails(tmp_path: Path) -> None:
    cases = _default_cases(positives=20, auto_negatives=10, include_rank_constraint=False)
    repo, ds = _build_git_dataset(tmp_path, cases=cases)
    report = check_local_dataset(ds, repo_root=repo)
    assert report.passed is False
    assert any("rank_constraints" in err for err in report.errors)


def test_manifest_sha256_mismatch_fails(tmp_path: Path) -> None:
    repo, ds = _build_git_dataset(tmp_path)
    (ds / "config" / "ranker.yaml").write_text("# tampered\n", encoding="utf-8")
    os.chmod(ds / "config" / "ranker.yaml", 0o600)
    report = check_local_dataset(ds, repo_root=repo)
    assert report.passed is False
    assert any("ranker.yaml" in err and "sha" in err.lower() for err in report.errors)


def test_unregistered_extra_file_fails(tmp_path: Path) -> None:
    repo, ds = _build_git_dataset(tmp_path)
    extra = ds / "extra.txt"
    extra.write_text("unregistered\n", encoding="utf-8")
    os.chmod(extra, 0o600)
    report = check_local_dataset(ds, repo_root=repo)
    assert report.passed is False
    assert any("extra.txt" in err for err in report.errors)


@pytest.mark.parametrize("sidecar_name", ["index.sqlite3-wal", "index.sqlite3-shm"])
def test_sqlite_sidecar_files_fail(tmp_path: Path, sidecar_name: str) -> None:
    repo, ds = _build_git_dataset(tmp_path)
    sidecar = ds / sidecar_name
    sidecar.write_bytes(b"sidecar")
    os.chmod(sidecar, 0o600)
    report = check_local_dataset(ds, repo_root=repo)
    assert report.passed is False
    assert any(sidecar_name in err for err in report.errors)


def test_symlink_inside_dataset_fails(tmp_path: Path) -> None:
    repo, ds = _build_git_dataset(tmp_path)
    (ds / "raw" / "alias.md").symlink_to(ds / "cases.yaml")
    report = check_local_dataset(ds, repo_root=repo)
    assert report.passed is False
    assert any("symlink" in err.lower() and "alias.md" in err for err in report.errors)


def test_manifest_yaml_parse_error_fails(tmp_path: Path) -> None:
    repo, ds = _build_git_dataset(tmp_path)
    (ds / "manifest.yaml").write_text("files: [unclosed\n", encoding="utf-8")
    os.chmod(ds / "manifest.yaml", 0o600)
    report = check_local_dataset(ds, repo_root=repo)
    assert report.passed is False
    assert any("failed to parse manifest.yaml" in err for err in report.errors)


@pytest.mark.parametrize("bad_path", ["../escape", "/abs/path", "."])
def test_manifest_illegal_paths_fail(tmp_path: Path, bad_path: str) -> None:
    repo, ds = _build_git_dataset(tmp_path)
    manifest = yaml.safe_load((ds / "manifest.yaml").read_text(encoding="utf-8"))
    manifest["files"][bad_path] = "0" * 64
    (ds / "manifest.yaml").write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    os.chmod(ds / "manifest.yaml", 0o600)
    report = check_local_dataset(ds, repo_root=repo)
    assert report.passed is False
    assert any("invalid manifest.files entry" in err and bad_path in err for err in report.errors)


def test_git_isolation_passes_when_ignored_and_fails_when_unignored_or_tracked(tmp_path: Path) -> None:
    # 1. Clean ignored dataset inside git repo -> PASS
    repo_ok = tmp_path / "repo-ok"
    _init_git_repo(repo_ok, gitignore="eval/local/\n")
    ds_ok = _build_valid_dataset(repo_ok / "eval" / "local" / "ds")
    res_ok = check_local_dataset(ds_ok)
    assert res_ok.passed is True, res_ok.errors
    assert res_ok.stats["git_checked"] is True

    # 2. Dataset not ignored (appears in git status --porcelain) -> FAIL
    repo_unignored = tmp_path / "repo-unignored"
    _init_git_repo(repo_unignored, gitignore="")
    ds_unignored = _build_valid_dataset(repo_unignored / "eval" / "local" / "ds")
    res_unignored = check_local_dataset(ds_unignored, repo_root=repo_unignored)
    assert res_unignored.passed is False
    assert any("git" in err.lower() for err in res_unignored.errors)

    # 3. Force-tracked file committed in git (appears in git ls-files) -> FAIL
    repo_tracked = tmp_path / "repo-tracked"
    _init_git_repo(repo_tracked, gitignore="eval/local/\n")
    ds_tracked = _build_valid_dataset(repo_tracked / "eval" / "local" / "ds")
    subprocess.run(
        ["git", "add", "-f", "eval/local/ds/cases.yaml"],
        cwd=repo_tracked,
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "commit", "-m", "track dataset file"],
        cwd=repo_tracked,
        check=True,
        capture_output=True,
        text=True,
    )
    res_tracked = check_local_dataset(ds_tracked, repo_root=repo_tracked)
    assert res_tracked.passed is False
    assert any("tracked" in err.lower() or "ls-files" in err.lower() for err in res_tracked.errors)


def test_git_isolation_nonexistent_repo_root_fails(tmp_path: Path) -> None:
    _repo, ds = _build_git_dataset(tmp_path)
    missing_root = tmp_path / "does-not-exist"
    report = check_local_dataset(ds, repo_root=missing_root)
    assert report.passed is False
    assert report.stats["git_checked"] is False
    assert report.stats["git_repo_root"] is None
    assert any("does not exist" in err and "repo_root" in err for err in report.errors)

    proc = _run_cli(str(ds), "--repo-root", str(missing_root))
    assert proc.returncode == 1
    assert "repo_root" in proc.stdout


def test_git_isolation_non_git_repo_root_fails(tmp_path: Path) -> None:
    _repo, ds = _build_git_dataset(tmp_path)
    non_git_dir = tmp_path / "plain-dir"
    non_git_dir.mkdir()
    report = check_local_dataset(ds, repo_root=non_git_dir)
    assert report.passed is False
    assert report.stats["git_checked"] is False
    assert any("not a git repository" in err for err in report.errors)


def test_git_isolation_dataset_outside_repo_root_fails(tmp_path: Path) -> None:
    repo_a = tmp_path / "repo-a"
    _init_git_repo(repo_a, gitignore="eval/local/\n")
    _repo_b, ds_b = _build_git_dataset(tmp_path / "other")

    report = check_local_dataset(ds_b, repo_root=repo_a)
    assert report.passed is False
    assert report.stats["git_checked"] is False
    assert any("outside" in err and "repo_root" in err for err in report.errors)


def test_git_isolation_no_git_repo_found_fails(tmp_path: Path) -> None:
    ds = _build_valid_dataset(tmp_path / "plain" / "ds")
    report = check_local_dataset(ds)
    assert report.passed is False
    assert report.stats["git_checked"] is False
    assert report.stats["git_repo_root"] is None
    assert any("no git repository found" in err.lower() for err in report.errors)


def test_git_isolation_git_command_failure_fails(tmp_path: Path) -> None:
    broken_repo = tmp_path / "broken-repo"
    (broken_repo / ".git").mkdir(parents=True)
    ds = _build_valid_dataset(broken_repo / "eval" / "local" / "ds")
    report = check_local_dataset(ds, repo_root=broken_repo)
    assert report.passed is False
    assert any("git ls-files failed" in err for err in report.errors)
    assert any("git status failed" in err for err in report.errors)


def test_cli_exit_codes_and_json_output(tmp_path: Path) -> None:
    repo, ds_ok = _build_git_dataset(tmp_path, dataset_name="ds-ok")

    proc_ok = _run_cli(str(ds_ok), "--repo-root", str(repo))
    assert proc_ok.returncode == 0, proc_ok.stdout + proc_ok.stderr
    assert "PASS" in proc_ok.stdout

    proc_ok_json = _run_cli(str(ds_ok), "--repo-root", str(repo), "--json")
    assert proc_ok_json.returncode == 0, proc_ok_json.stderr
    payload_ok = json.loads(proc_ok_json.stdout)
    assert payload_ok["passed"] is True
    assert payload_ok["errors"] == []
    assert payload_ok["stats"]["git_checked"] is True

    # Introduce multiple failures for exit 1 verification.
    os.chmod(ds_ok / "cases.yaml", 0o644)
    sidecar = ds_ok / "index.sqlite3-wal"
    sidecar.write_bytes(b"wal")
    os.chmod(sidecar, 0o600)

    proc_fail = _run_cli(str(ds_ok), "--repo-root", str(repo))
    assert proc_fail.returncode == 1
    combined = proc_fail.stdout + proc_fail.stderr
    assert "0600" in combined
    assert "index.sqlite3-wal" in combined

    proc_fail_json = _run_cli(str(ds_ok), "--repo-root", str(repo), "--json")
    assert proc_fail_json.returncode == 1
    payload_fail = json.loads(proc_fail_json.stdout)
    assert payload_fail["passed"] is False
    assert len(payload_fail["errors"]) >= 2

    proc_missing = _run_cli(str(tmp_path / "nonexistent"), "--repo-root", str(repo))
    assert proc_missing.returncode == 1
