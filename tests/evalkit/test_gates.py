from __future__ import annotations

import pytest

from agent_context.evalkit.gates import (
    evaluate_eval_gates,
    evaluate_manual_recall_drop,
    evaluate_negative_false_injection,
    evaluate_positive_prompt_hit_rate,
    evaluate_prompt_level_clean_precision,
    evaluate_superseded_rank_order,
)


def _assert_gate_shape(gate: dict) -> None:
    assert set(gate) == {"name", "threshold", "observed", "status", "detail"}
    assert gate["status"] in ("pass", "fail", "n/a")
    assert isinstance(gate["detail"], str) and gate["detail"]


def test_manual_recall_drop_na_without_baseline_or_non_holdout():
    g1 = evaluate_manual_recall_drop(partition="holdout", current_recall=0.80, baseline_recall=None)
    _assert_gate_shape(g1)
    assert g1["name"] == "manual_recall_drop"
    assert g1["status"] == "n/a" and "第一版只建立 baseline" in g1["detail"]

    g2 = evaluate_manual_recall_drop(partition="calibration", current_recall=0.70, baseline_recall=0.90)
    _assert_gate_shape(g2)
    assert g2["status"] == "n/a" and "第一版只建立 baseline" in g2["detail"]

    g3 = evaluate_manual_recall_drop(partition="holdout", current_recall=None, baseline_recall=0.80)
    _assert_gate_shape(g3)
    assert g3["status"] == "n/a"


def test_manual_recall_drop_5pp_boundary():
    # Exact 5pp drop (0.80 -> 0.75 has IEEE 754 representation 0.050000000000000044) must pass.
    exact = evaluate_manual_recall_drop(partition="holdout", current_recall=0.75, baseline_recall=0.80)
    _assert_gate_shape(exact)
    assert exact["status"] == "pass"
    assert exact["observed"] == pytest.approx(0.05)

    improved = evaluate_manual_recall_drop(partition="holdout", current_recall=0.90, baseline_recall=0.80)
    assert improved["status"] == "pass"

    dropped = evaluate_manual_recall_drop(partition="holdout", current_recall=0.749, baseline_recall=0.80)
    _assert_gate_shape(dropped)
    assert dropped["status"] == "fail"
    assert dropped["observed"] == pytest.approx(0.051)


def test_manual_recall_drop_records_baseline_metadata():
    g = evaluate_manual_recall_drop(
        partition="holdout",
        current_recall=0.75,
        baseline_recall=0.80,
        baseline_sha256="deadbeef" * 8,
        baseline_partition="holdout",
        baseline_metric="group_recall@5",
    )
    _assert_gate_shape(g)
    assert g["status"] == "pass"
    assert "metric=group_recall@5" in g["detail"]
    assert "baseline_partition=holdout" in g["detail"]
    assert f"baseline_sha256={'deadbeef' * 8}" in g["detail"]


def test_negative_false_injection_threshold():
    na_zero = evaluate_negative_false_injection(0, negative_cases=0)
    _assert_gate_shape(na_zero)
    assert na_zero["status"] == "n/a" and na_zero["observed"] is None

    for n in (1, 9):
        na_under = evaluate_negative_false_injection(0, negative_cases=n)
        _assert_gate_shape(na_under)
        assert na_under["status"] == "n/a"
        assert na_under["observed"] == 0
        assert f"0/{n} 個負例發生錯誤注入，但不足 spec 8.6 要求的初始 10 個負例下限，需補滿 10 例才可判定通過" == na_under["detail"]

    ok = evaluate_negative_false_injection(0, negative_cases=10)
    _assert_gate_shape(ok)
    assert ok["status"] == "pass" and ok["threshold"] == "== 0" and ok["observed"] == 0

    for n in (1, 9, 10):
        bad = evaluate_negative_false_injection(1, negative_cases=n)
        _assert_gate_shape(bad)
        assert bad["status"] == "fail" and bad["observed"] == 1


def test_positive_prompt_hit_rate_80_percent_boundary():
    na = evaluate_positive_prompt_hit_rate(0, 0)
    _assert_gate_shape(na)
    assert na["status"] == "n/a"

    exact = evaluate_positive_prompt_hit_rate(4, 5)
    _assert_gate_shape(exact)
    assert exact["status"] == "pass" and exact["threshold"] == ">= 0.80" and exact["observed"] == 0.8

    below = evaluate_positive_prompt_hit_rate(79, 100)
    _assert_gate_shape(below)
    assert below["status"] == "fail" and below["observed"] == 0.79


def test_prompt_level_clean_precision_100_percent_boundary():
    na = evaluate_prompt_level_clean_precision(0, 0)
    _assert_gate_shape(na)
    assert na["status"] == "n/a"

    ok = evaluate_prompt_level_clean_precision(10, 10)
    _assert_gate_shape(ok)
    assert ok["status"] == "pass" and ok["threshold"] == "== 1.0" and ok["observed"] == 1.0

    bad = evaluate_prompt_level_clean_precision(99, 100)
    _assert_gate_shape(bad)
    assert bad["status"] == "fail" and bad["observed"] == 0.99


def test_superseded_rank_order_100_percent_invariant():
    na = evaluate_superseded_rank_order(0, 0)
    _assert_gate_shape(na)
    assert na["status"] == "n/a"

    ok = evaluate_superseded_rank_order(3, 3)
    _assert_gate_shape(ok)
    assert ok["status"] == "pass" and ok["threshold"] == "== 1.0" and ok["observed"] == 1.0

    bad = evaluate_superseded_rank_order(2, 3)
    _assert_gate_shape(bad)
    assert bad["status"] == "fail" and bad["observed"] == pytest.approx(2 / 3)


def test_evaluate_eval_gates_aggregates_manual_and_auto():
    manual_metrics = {
        "new_search": {"group_recall@5": 0.75, "rank_constraints_held": 1, "rank_constraints_total": 1},
    }
    auto_metrics = {
        "negatives": 10,
        "negative_false_injections": 0,
        "positives": 5,
        "positive_hits": 4,
        "injected_cases": 4,
        "clean_injected_cases": 4,
        "rank_constraints_held": 1,
        "rank_constraints_total": 1,
    }
    gates = evaluate_eval_gates(
        partition="holdout",
        manual_metrics=manual_metrics,
        auto_metrics=auto_metrics,
        baseline_recall=0.80,
    )
    assert [g["name"] for g in gates] == [
        "manual_recall_drop",
        "negative_false_injection",
        "positive_prompt_hit_rate",
        "prompt_level_clean_precision",
        "superseded_rank_order",
    ]
    assert all(g["status"] == "pass" for g in gates)
    for g in gates:
        _assert_gate_shape(g)


def test_evaluate_eval_gates_without_auto_marks_auto_gates_na():
    manual_metrics = {
        "new_search": {"group_recall@5": 0.80, "rank_constraints_held": 0, "rank_constraints_total": 0},
    }
    gates = evaluate_eval_gates(
        partition="calibration",
        manual_metrics=manual_metrics,
        auto_metrics=None,
        baseline_recall=None,
    )
    by_name = {g["name"]: g for g in gates}
    assert all(g["status"] == "n/a" for g in by_name.values())
    assert "第一版只建立 baseline" in by_name["manual_recall_drop"]["detail"]
