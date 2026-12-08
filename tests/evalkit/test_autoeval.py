from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from agent_context.evalkit.run import run_eval
from tests.evalkit.test_freeze import _case, _freeze, _row
from tests.evalkit.test_run import _prepare
from tests.hooks.prompt_support import HINT_YAML
from tests.query.conftest import IndexedProject, clock, indexed_project  # noqa: F401


def _write_permissive_hint(proj: IndexedProject, **overrides) -> None:
    data = {**HINT_YAML, **overrides}
    (proj.config_dir / "auto-hint.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")


def _auto_dataset(proj: IndexedProject, tmp_path: Path, clock, cases: list[dict], *, hint_overrides: dict | None = None, out: str = "ds") -> Path:
    _prepare(proj)
    _write_permissive_hint(proj, **(hint_overrides or {}))
    _freeze(proj, tmp_path, clock, cases, out=out)
    return tmp_path / out


def _run_auto(ds: Path, tmp_path: Path, *, partition: str = "calibration", modes=("auto",), baseline: Path | None = None):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return run_eval(ds, partition=partition, workdir=work, modes=modes, baseline=baseline)


def test_auto_eval_scores_positives_negatives_and_clean_precision(indexed_project, tmp_path, clock):
    proj = indexed_project
    _prepare(proj)
    heavy = _row(proj, "approved-memory", "chunk-heavy.md")
    light = _row(proj, "approved-memory", "chunk-light.md")
    deploy = _row(proj, "approved-memory", "deploy-active.md")
    cases = [
        # Positive hit & clean: only deploy-active matches "pipeline job"
        _case(id="pos-clean", mode="auto", prompt="pipeline job", baseline_terms=["pipeline"], expected_paths=[deploy[0]]),
        # Positive hit but unclean: "marmalade" injects both chunk-heavy and chunk-light, but only chunk-heavy is allowed
        _case(id="pos-unclean", mode="auto", prompt="marmalade", baseline_terms=["marmalade"], expected_paths=[heavy[0]]),
        # Positive miss: no doc matches
        _case(id="pos-miss", mode="auto", prompt="nonexistent xylophone token", baseline_terms=["xylophone"], expected_paths=[deploy[0]]),
        # Negative clean: no doc matches
        _case(id="neg-clean", mode="auto", prompt="unrelated zebra query", baseline_terms=["zebra"]),
        # Negative false injection: "reviewable commits" matches global-style.md
        _case(id="neg-false", mode="auto", prompt="reviewable commits", baseline_terms=["reviewable"], must_not_inject_paths=[_row(proj, "approved-memory", "global-style.md")[0]]),
    ]
    _write_permissive_hint(proj)
    _freeze(proj, tmp_path, clock, cases)
    ds = tmp_path / "ds"

    report = _run_auto(ds, tmp_path)
    assert report.auto is not None
    assert report.auto["hint_version"] == HINT_YAML["hint_version"]
    m = report.auto["metrics"]
    assert m["cases_scored"] == 5
    assert m["positives"] == 3 and m["negatives"] == 2
    assert m["positive_hits"] == 2
    assert m["positive_prompt_hit_rate"] == pytest.approx(2 / 3)
    assert m["negative_false_injections"] == 1
    # Injected cases: pos-clean (clean), pos-unclean (unclean: light not allowed), neg-false (unclean)
    assert m["injected_cases"] == 3
    assert m["clean_injected_cases"] == 1
    assert m["prompt_level_clean_precision"] == pytest.approx(1 / 3)
    assert m["must_not_inject_violations"] == 1

    by_id = {c["id"]: c for c in report.auto["cases"]}
    assert by_id["pos-clean"]["injected_groups"] == [deploy[1]]
    assert by_id["pos-clean"]["hit"] is True and by_id["pos-clean"]["clean_injection"] is True
    assert set(by_id["pos-unclean"]["injected_groups"]) == {heavy[1], light[1]}
    assert by_id["pos-unclean"]["hit"] is True and by_id["pos-unclean"]["clean_injection"] is False
    assert by_id["pos-miss"]["hit"] is False and by_id["pos-miss"]["clean_injection"] is None
    assert by_id["neg-clean"]["false_injection"] is False and by_id["neg-clean"]["clean_injection"] is None
    assert by_id["neg-false"]["false_injection"] is True and by_id["neg-false"]["must_not_inject_violations"]


def test_auto_eval_applies_prompt_skip_rules_and_no_session_dedup(indexed_project, tmp_path, clock):
    proj = indexed_project
    _prepare(proj)
    style = _row(proj, "approved-memory", "global-style.md")
    heavy = _row(proj, "approved-memory", "chunk-heavy.md")
    cases = [
        _case(id="short", mode="auto", prompt="abc", baseline_terms=["abc"]),
        _case(id="slash", mode="auto", prompt="/compact reviewable commits", baseline_terms=["reviewable"]),
        _case(id="path-not-slash", mode="auto", prompt="/docs/a marmalade", baseline_terms=["marmalade"], expected_paths=[heavy[0]]),
        _case(id="repeat-1", mode="auto", prompt="reviewable commits", baseline_terms=["reviewable"], expected_paths=[style[0]]),
        _case(id="repeat-2", mode="auto", prompt="reviewable commits", baseline_terms=["reviewable"], expected_paths=[style[0]]),
    ]
    _write_permissive_hint(proj, min_prompt_chars=4)
    _freeze(proj, tmp_path, clock, cases)
    report = _run_auto(tmp_path / "ds", tmp_path)
    by_id = {c["id"]: c for c in report.auto["cases"]}

    assert by_id["short"]["skip_reason"] == "skip:short_prompt" and by_id["short"]["injected_groups"] == []
    assert by_id["slash"]["skip_reason"] == "skip:slash_command" and by_id["slash"]["injected_groups"] == []
    assert by_id["path-not-slash"]["skip_reason"] is None and heavy[1] in by_id["path-not-slash"]["injected_groups"]
    # New session per case: no session dedup across repeat-1 and repeat-2.
    assert by_id["repeat-1"]["injected_groups"] == [style[1]]
    assert by_id["repeat-2"]["injected_groups"] == [style[1]]


def test_auto_eval_respects_max_hints_and_max_total_chars_skip_continue(indexed_project, tmp_path, clock):
    proj = indexed_project
    _prepare(proj)
    heavy = _row(proj, "approved-memory", "chunk-heavy.md")
    light = _row(proj, "approved-memory", "chunk-light.md")
    # Limit max_hints to 1 so only the top ranked result is injected.
    ds1 = _auto_dataset(
        proj, tmp_path, clock,
        [_case(id="cap1", mode="auto", prompt="marmalade", baseline_terms=["marmalade"], expected_paths=[heavy[0]])],
        hint_overrides={"max_hints": 1}, out="ds1",
    )
    r1 = _run_auto(ds1, tmp_path)
    assert r1.auto["cases"][0]["injected_groups"] == [heavy[1]]

    # Add two docs where #1 (higher score) renders longer than max_total_chars, while #2 fits!
    (proj.approved_dir / "z-long-but-top.md").write_text(
        f"---\nname: z-long-but-top\nsummary: {'x' * 180}\n---\naardvark aardvark aardvark\n", encoding="utf-8"
    )
    (proj.approved_dir / "z-short-second.md").write_text(
        "---\nname: z-short-second\n---\naardvark\n", encoding="utf-8"
    )
    from agent_context.store import sync as store_sync
    assert store_sync.reconcile(proj.config).outcome == "succeeded"
    long_row = _row(proj, "approved-memory", "z-long-but-top.md")
    short_row = _row(proj, "approved-memory", "z-short-second.md")
    ds2 = _auto_dataset(
        proj, tmp_path, clock,
        [_case(id="skip-long", mode="auto", prompt="aardvark", baseline_terms=["aardvark"], expected_paths=[short_row[0]])],
        hint_overrides={"max_total_chars": 260}, out="ds2",
    )
    r2 = _run_auto(ds2, tmp_path)
    c2 = r2.auto["cases"][0]
    assert c2["search_groups"][0] == long_row[1] and short_row[1] in c2["search_groups"]
    assert c2["injected_groups"] == [short_row[1]]
    rejected_reasons = {cand["content_group_id"]: cand["reject_reason"] for cand in c2["candidates"]}
    assert rejected_reasons[long_row[1]] == "too_long"
    assert rejected_reasons[short_row[1]] is None
    assert light[1] not in c2["injected_groups"]


def test_auto_eval_uses_frozen_auto_hint_config_not_repo_config(indexed_project, tmp_path, clock):
    proj = indexed_project
    _prepare(proj)
    style = _row(proj, "approved-memory", "global-style.md")
    cases = [_case(id="p", mode="auto", prompt="reviewable commits", baseline_terms=["reviewable"], expected_paths=[style[0]])]
    # Freeze with permissive hint config, then overwrite proj.config_dir / auto-hint.yaml with strict min_score.
    ds = _auto_dataset(proj, tmp_path, clock, cases, hint_overrides={"min_score": 0.0})
    (proj.config_dir / "auto-hint.yaml").write_text(yaml.safe_dump({**HINT_YAML, "min_score": 999.0}), encoding="utf-8")
    shutil.rmtree(proj.config_dir)

    report = _run_auto(ds, tmp_path)
    assert report.auto["metrics"]["positive_hits"] == 1
    assert report.auto["cases"][0]["injected_groups"] == [style[1]]


def test_auto_eval_checks_rank_constraints_and_gates(indexed_project, tmp_path, clock):
    proj = indexed_project
    _prepare(proj)
    active = _row(proj, "approved-memory", "deploy-active.md")
    old = _row(proj, "approved-memory", "deploy-old.md")
    cases = [
        _case(
            id="rank-ok", mode="auto", prompt="pipeline job", baseline_terms=["pipeline"],
            expected_paths=[active[0]], rank_constraints=[{"before": active[0], "after": old[0]}],
        ),
        _case(
            id="rank-bad", mode="auto", prompt="pipeline job", baseline_terms=["pipeline"],
            expected_paths=[active[0]], rank_constraints=[{"before": old[0], "after": active[0]}],
        ),
    ]
    ds = _auto_dataset(proj, tmp_path, clock, cases)
    report = _run_auto(ds, tmp_path)
    by_id = {c["id"]: c for c in report.auto["cases"]}
    assert by_id["rank-ok"]["rank_constraints_held"] == [True]
    assert by_id["rank-bad"]["rank_constraints_held"] == [False]
    assert report.auto["metrics"]["rank_constraints_held"] == 1
    assert report.auto["metrics"]["rank_constraints_total"] == 2
    assert report.auto["metrics"]["rank_constraints_pass_rate"] == 0.5
    gates = {g["name"]: g for g in report.gates}
    assert gates["superseded_rank_order"]["status"] == "fail"
    assert gates["positive_prompt_hit_rate"]["status"] == "pass"

    data = json.loads(report.json_path.read_text())
    assert data["auto"]["metrics"]["rank_constraints_pass_rate"] == 0.5
    assert len(data["gates"]) == 5
    md = report.md_path.read_text()
    assert "Auto" in md and ("Gates" in md or "門檻" in md)
    assert "True" not in md and "False" not in md and "None" not in md
