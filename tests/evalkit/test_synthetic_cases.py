from __future__ import annotations

import getpass
import hashlib
import re
import sys
from pathlib import Path

import pytest
import yaml

from agent_context.evalkit.cases import load_cases
from agent_context.evalkit.freeze import freeze_dataset
from agent_context.evalkit.run import run_eval
from agent_context.runtime.statefiles import SYSTEM_CLOCK

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
EXISTING_CORPUS_SHA256 = {
    "boundary.md": "13b2903692acda9ba907a8aa5877e988fd3049cf3d5e364816f7b5aa92fd845c",
    "chunk-heavy.md": "fdd5fcb0464a39f09f94b4a800163086a993291d0d0862730e28342fa1adab55",
    "chunk-light.md": "89baaf902ae0e0b0561cca8330670bc1c01ccebd402b1c8e3db5faa0ea424d33",
    "dated.md": "0db0518352994c041754219898fbd65a3076fafc6363a216f4c749ee4fccd63a",
    "frontmatter-only.md": "a79bc2a8e50697a95e8aae5b4a0635c730e2f20d0a3b926aa64b6025530ed87d",
    "short-term.md": "080a0a77124809e738df99ef05cb51484bf171188d345ec6a26d20403f3bd00e",
    "tie-a.md": "fcca925e5dacead2b552f34cdacc74862e5abf2d4165e3a00ff09c30cd36b797",
    "tie-b.md": "e3e464202ae86a5ea55f9465ff5b47f8aecf0986ff16a68a4ad754980cbefb40",
}
EXPECTED_MANUAL_NEGATIVES = {
    "calibration": ("cal-manual-neg-absent",),
    "holdout": ("hold-manual-neg-boundary",),
}


def _assert_existing_corpus_unchanged(corpus_dir: Path) -> None:
    """Verify the 8 pre-existing corpus files exist and retain their exact byte-level SHA-256 hashes."""
    for name, expected_sha in EXISTING_CORPUS_SHA256.items():
        path = corpus_dir / name
        assert path.is_file(), f"missing existing corpus file: {path}"
        actual_sha = hashlib.sha256(path.read_bytes()).hexdigest()
        assert actual_sha == expected_sha, f"existing corpus file {name} changed: {actual_sha} != {expected_sha}"


def _assert_manual_negatives_empty(report, partition: str) -> None:
    """Assert every manual negative case in `partition` has must_not_return coverage and returns empty top5."""
    manual_negatives = [c for c in report.cases if c["expected_total"] == 0]
    assert tuple(c["id"] for c in manual_negatives) == EXPECTED_MANUAL_NEGATIVES[partition]
    for neg_case in manual_negatives:
        assert neg_case["must_not_return"], f"{neg_case['id']} must define must_not_return constraints"
        assert neg_case["new_search"]["top5"] == [], (
            f"{neg_case['id']} unexpectedly returned results: {neg_case['new_search']['top5']}"
        )
        assert neg_case["new_search"]["must_not_return_violations"] == [], (
            f"{neg_case['id']} violated must_not_return: {neg_case['new_search']['must_not_return_violations']}"
        )


def _eval_cli():
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
        inserted = True
    else:
        inserted = False
    try:
        import eval as eval_cli  # scripts/eval.py
    finally:
        if inserted and sys.path and sys.path[0] == scripts_dir:
            sys.path.pop(0)
    return eval_cli


def test_build_synthetic_env_isolated_and_passes_both_partitions(tmp_path: Path):
    from agent_context.evalkit.synthetic import SyntheticEnv, build_synthetic_env

    env = build_synthetic_env(tmp_path / "env")
    assert isinstance(env, SyntheticEnv)

    resolved_root = (tmp_path / "env").resolve()
    assert env.root.resolve() == resolved_root
    for path in (env.config_dir, env.local_config_path, env.cases_path, env.state_dir, env.corpus_dir):
        assert path.resolve().is_relative_to(resolved_root)

    assert env.config.local.auto_hint.mode == "off"
    assert env.config.local.auto_hint.log_prompt_text is False
    assert (env.state_dir / "index.db").is_file()
    _assert_existing_corpus_unchanged(env.corpus_dir)

    # Both the committed draft and the env-resolved draft must load cleanly.
    committed_cases = load_cases(REPO_ROOT / "eval" / "synthetic" / "cases.yaml")
    env_cases = load_cases(env.cases_path)
    assert len(committed_cases) == len(env_cases) > 0

    dataset_dir = tmp_path / "frozen"
    manifest = freeze_dataset(
        env.config,
        env.config_dir,
        env.local_config_path,
        env.cases_path,
        dataset_dir,
        clock=SYSTEM_CLOCK,
    )
    assert manifest.case_count == len(env_cases)

    workdir = tmp_path / "work"
    workdir.mkdir()

    reports = {}
    for partition in ("calibration", "holdout"):
        report = run_eval(
            dataset_dir,
            partition=partition,
            workdir=workdir,
            modes=("manual", "auto"),
        )
        reports[partition] = report

        # Manual search & rg baseline produced normally with zero violations and full rank consistency.
        assert report.metrics["new_search"]["cases_scored"] > 0
        assert report.metrics["rg_baseline"]["cases_scored"] > 0
        assert report.metrics["new_search"]["must_not_return_violations"] == 0
        assert report.metrics["new_search"]["rank_constraints_total"] > 0
        assert report.metrics["new_search"]["rank_constraints_held"] == report.metrics["new_search"]["rank_constraints_total"]
        assert report.metrics["new_search"]["group_recall@5"] == pytest.approx(1.0)
        _assert_manual_negatives_empty(report, partition)

        # Auto evaluation uses shipped h0-uncalibrated and passes all 4 auto gates.
        assert report.auto is not None
        assert report.auto["hint_version"] == "h0-uncalibrated"
        am = report.auto["metrics"]
        assert am["positives"] >= 3
        assert am["negatives"] >= 10
        assert am["negative_false_injections"] == 0
        assert am["positive_prompt_hit_rate"] >= 0.80
        assert am["prompt_level_clean_precision"] == pytest.approx(1.0)
        assert am["must_not_inject_violations"] == 0
        assert am["rank_constraints_total"] > 0
        assert am["rank_constraints_pass_rate"] == pytest.approx(1.0)

        gates = {g["name"]: g for g in report.gates}
        for gate_name in (
            "negative_false_injection",
            "positive_prompt_hit_rate",
            "prompt_level_clean_precision",
            "superseded_rank_order",
        ):
            assert gates[gate_name]["status"] == "pass", f"{partition} {gate_name}: {gates[gate_name]}"
        assert gates["manual_recall_drop"]["status"] == "n/a"

    # Holdout with baseline report passes manual_recall_drop too.
    holdout_baseline = tmp_path / "holdout_manual_baseline.json"
    holdout_manual = run_eval(dataset_dir, partition="holdout", workdir=workdir, modes=("manual",))
    holdout_baseline.write_text(holdout_manual.json_path.read_text(encoding="utf-8"), encoding="utf-8")
    holdout_with_base = run_eval(
        dataset_dir,
        partition="holdout",
        workdir=workdir,
        modes=("manual", "auto"),
        baseline=holdout_baseline,
    )
    assert all(g["status"] == "pass" for g in holdout_with_base.gates), holdout_with_base.gates


def test_synthetic_gates_fail_on_false_injection_and_rank_violation(tmp_path: Path):
    from agent_context.evalkit.synthetic import build_synthetic_env

    env = build_synthetic_env(tmp_path / "env")
    raw_cases = yaml.safe_load(env.cases_path.read_text(encoding="utf-8"))
    current_path = str((env.corpus_dir / "release-current.md").resolve())
    superseded_path = str((env.corpus_dir / "release-superseded.md").resolve())

    # 1) Deliberate negative false-injection case -> negative_false_injection & prompt_level_clean_precision fail, CLI exits 2.
    bad_neg_cases = list(raw_cases["cases"])
    bad_neg_cases.append({
        "id": "deliberate-false-injection",
        "partition": "calibration",
        "mode": "auto",
        "prompt": "canary release promotion smoke verification",
        "baseline_terms": ["canary"],
        "must_not_inject_paths": [current_path],
    })
    bad_neg_draft = tmp_path / "bad_neg_cases.yaml"
    bad_neg_draft.write_text(yaml.safe_dump({"cases": bad_neg_cases}, allow_unicode=True, sort_keys=False), encoding="utf-8")
    ds_neg = tmp_path / "ds_neg"
    freeze_dataset(env.config, env.config_dir, env.local_config_path, bad_neg_draft, ds_neg, clock=SYSTEM_CLOCK)

    work = tmp_path / "work"
    work.mkdir()
    neg_report = run_eval(ds_neg, partition="calibration", workdir=work, modes=("auto",))
    neg_gates = {g["name"]: g for g in neg_report.gates}
    assert neg_gates["negative_false_injection"]["status"] == "fail"
    assert neg_gates["negative_false_injection"]["observed"] >= 1
    assert neg_gates["prompt_level_clean_precision"]["status"] == "fail"

    cli = _eval_cli()
    assert cli.main(["run", "--dataset", str(ds_neg), "--partition", "calibration", "--modes", "auto", "--gates"]) == 2

    # 2) Deliberate rank_constraints violation -> superseded_rank_order fails, CLI exits 2.
    bad_rank_cases = list(raw_cases["cases"])
    bad_rank_cases.append({
        "id": "deliberate-rank-violation",
        "partition": "calibration",
        "mode": "auto",
        "prompt": "canary release promotion smoke verification",
        "baseline_terms": ["canary"],
        "expected_paths": [current_path],
        "rank_constraints": [{"before": superseded_path, "after": current_path}],
    })
    bad_rank_draft = tmp_path / "bad_rank_cases.yaml"
    bad_rank_draft.write_text(yaml.safe_dump({"cases": bad_rank_cases}, allow_unicode=True, sort_keys=False), encoding="utf-8")
    ds_rank = tmp_path / "ds_rank"
    freeze_dataset(env.config, env.config_dir, env.local_config_path, bad_rank_draft, ds_rank, clock=SYSTEM_CLOCK)

    rank_report = run_eval(ds_rank, partition="calibration", workdir=work, modes=("auto",))
    rank_gates = {g["name"]: g for g in rank_report.gates}
    assert rank_gates["superseded_rank_order"]["status"] == "fail"
    assert cli.main(["run", "--dataset", str(ds_rank), "--partition", "calibration", "--modes", "auto", "--gates"]) == 2


def test_manual_negative_checks_fail_when_results_returned(tmp_path: Path):
    """Counter-proof: manual negative cases returning results fail both top5 == [] and must_not_return_violations."""
    from agent_context.evalkit.synthetic import build_synthetic_env

    env = build_synthetic_env(tmp_path / "env")
    raw_cases = yaml.safe_load(env.cases_path.read_text(encoding="utf-8"))
    mutated_prompts = {
        "cal-manual-neg-absent": "canary release promotion",
        "hold-manual-neg-boundary": "cache invalidation",
    }
    mutated_cases = []
    for entry in raw_cases["cases"]:
        case = dict(entry)
        if case["id"] in mutated_prompts:
            case["prompt"] = mutated_prompts[case["id"]]
        mutated_cases.append(case)

    bad_manual_draft = tmp_path / "bad_manual_cases.yaml"
    bad_manual_draft.write_text(
        yaml.safe_dump({"cases": mutated_cases}, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    ds_bad = tmp_path / "ds_bad_manual"
    freeze_dataset(env.config, env.config_dir, env.local_config_path, bad_manual_draft, ds_bad, clock=SYSTEM_CLOCK)

    work = tmp_path / "work"
    work.mkdir()
    for partition, neg_id in (("calibration", "cal-manual-neg-absent"), ("holdout", "hold-manual-neg-boundary")):
        report = run_eval(ds_bad, partition=partition, workdir=work, modes=("manual",))
        assert report.metrics["new_search"]["must_not_return_violations"] >= 1
        neg_case = next(c for c in report.cases if c["id"] == neg_id)
        assert neg_case["new_search"]["top5"] != []
        assert neg_case["new_search"]["must_not_return_violations"] != []
        with pytest.raises(AssertionError, match="unexpectedly returned results"):
            _assert_manual_negatives_empty(report, partition)


def test_synthetic_files_contain_no_local_user_paths_and_keep_existing_corpus():
    corpus_dir = REPO_ROOT / "eval" / "synthetic" / "corpus"
    _assert_existing_corpus_unchanged(corpus_dir)

    home_str = str(Path.home())
    username = getpass.getuser()
    forbidden_prefix = "/" + "Users/"
    targets = [
        REPO_ROOT / "eval" / "synthetic" / "cases.yaml",
        REPO_ROOT / "eval" / "synthetic" / "README.md",
        REPO_ROOT / "src" / "agent_context" / "evalkit" / "synthetic.py",
        Path(__file__),
        *sorted(corpus_dir.glob("*.md")),
    ]
    for path in targets:
        text = path.read_text(encoding="utf-8")
        assert forbidden_prefix not in text, path
        assert home_str not in text, path
        assert re.search(rf"\b{re.escape(username)}\b", text) is None, path
