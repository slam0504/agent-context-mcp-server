"""Spec 8.6 evaluation gate checks (pure functions returning a uniform gate record)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

GateStatus = Literal["pass", "fail", "n/a"]

_RECALL_DROP_LIMIT = 0.05
_HIT_RATE_MIN = 0.80
_MIN_NEGATIVE_CASES = 10
_EPS = 1e-9


def constraint_holds(ranked_groups: list[str], constraint: dict[str, str]) -> bool:
    """`before` must appear in `ranked_groups` and ahead of `after` (an absent `after` is behind it)."""
    if constraint["before"] not in ranked_groups:
        return False
    if constraint["after"] not in ranked_groups:
        return True
    return ranked_groups.index(constraint["before"]) < ranked_groups.index(constraint["after"])


def gate_result(
    name: str,
    threshold: str,
    observed: Any,
    status: GateStatus,
    detail: str,
) -> dict[str, Any]:
    """Return the unified gate record shape shared across evaluation and benchmarks."""
    if status not in ("pass", "fail", "n/a"):
        raise ValueError(f"invalid gate status {status!r}")
    return {
        "name": name,
        "threshold": threshold,
        "observed": observed,
        "status": status,
        "detail": detail,
    }


def _baseline_meta_suffix(
    baseline_sha256: str | None,
    baseline_partition: str | None,
    baseline_metric: str,
) -> str:
    if baseline_sha256 is None:
        return ""
    part_label = baseline_partition or "—"
    return f" (metric={baseline_metric}, baseline_partition={part_label}, baseline_sha256={baseline_sha256})"


def evaluate_manual_recall_drop(
    *,
    partition: str,
    current_recall: float | None,
    baseline_recall: float | None,
    baseline_sha256: str | None = None,
    baseline_partition: str | None = None,
    baseline_metric: str = "group_recall@5",
) -> dict[str, Any]:
    """Holdout manual group_recall@5 must not drop more than 5pp relative to baseline."""
    name = "manual_recall_drop"
    threshold = "drop <= 0.05"
    meta = _baseline_meta_suffix(baseline_sha256, baseline_partition, baseline_metric)
    if partition != "holdout":
        return gate_result(name, threshold, None, "n/a", f"第一版只建立 baseline；僅 holdout 分區對照 baseline 判定{meta}")
    if baseline_recall is None:
        reason = (
            f"第一版只建立 baseline；baseline 報告無 {baseline_metric} 值{meta}"
            if baseline_sha256 is not None
            else "第一版只建立 baseline；未提供 baseline 報告"
        )
        return gate_result(name, threshold, None, "n/a", reason)
    if current_recall is None:
        return gate_result(name, threshold, None, "n/a", f"無 manual 正例可供計算 group_recall@5{meta}")
    drop = baseline_recall - current_recall
    observed = round(drop, 6)
    status: GateStatus = "pass" if drop <= _RECALL_DROP_LIMIT + _EPS else "fail"
    detail = f"baseline={baseline_recall:.4f}, current={current_recall:.4f}, drop={observed:.4f}{meta}"
    return gate_result(name, threshold, observed, status, detail)


def evaluate_negative_false_injection(false_injections: int, *, negative_cases: int) -> dict[str, Any]:
    """Negative auto cases must have zero injections and at least 10 cases to pass (spec 8.6)."""
    name = "negative_false_injection"
    threshold = "== 0"
    if negative_cases <= 0:
        if false_injections > 0:
            return gate_result(name, threshold, false_injections, "fail", f"{false_injections}/{negative_cases} 個負例發生錯誤注入")
        return gate_result(name, threshold, None, "n/a", "無 auto 負例案例可供判定")
    if false_injections > 0:
        return gate_result(name, threshold, false_injections, "fail", f"{false_injections}/{negative_cases} 個負例發生錯誤注入")
    if negative_cases < _MIN_NEGATIVE_CASES:
        detail = (
            f"0/{negative_cases} 個負例發生錯誤注入，但不足 spec 8.6 要求的初始 {_MIN_NEGATIVE_CASES} 個負例下限，"
            f"需補滿 {_MIN_NEGATIVE_CASES} 例才可判定通過"
        )
        return gate_result(name, threshold, 0, "n/a", detail)
    return gate_result(name, threshold, 0, "pass", f"0/{negative_cases} 個負例發生錯誤注入")


def evaluate_positive_prompt_hit_rate(hits: int, positives: int) -> dict[str, Any]:
    """At least 80% of positive auto cases must receive a relevant hint."""
    name = "positive_prompt_hit_rate"
    threshold = ">= 0.80"
    if positives <= 0:
        return gate_result(name, threshold, None, "n/a", "無 auto 正例案例可供判定")
    rate = hits / positives
    observed = round(rate, 6)
    status: GateStatus = "pass" if rate + _EPS >= _HIT_RATE_MIN else "fail"
    detail = f"{hits}/{positives} 個正例取得允許提示 ({observed:.4f})"
    return gate_result(name, threshold, observed, status, detail)


def evaluate_prompt_level_clean_precision(clean_cases: int, injected_cases: int) -> dict[str, Any]:
    """Every injected hint in an injected case must belong to the case's allowed list."""
    name = "prompt_level_clean_precision"
    threshold = "== 1.0"
    if injected_cases <= 0:
        return gate_result(name, threshold, None, "n/a", "無收到注入的 auto 案例可供判定")
    precision = clean_cases / injected_cases
    observed = round(precision, 6)
    status: GateStatus = "pass" if clean_cases == injected_cases else "fail"
    detail = f"{clean_cases}/{injected_cases} 個收到注入的案例完全屬於允許清單 ({observed:.4f})"
    return gate_result(name, threshold, observed, status, detail)


def evaluate_superseded_rank_order(held: int, total: int) -> dict[str, Any]:
    """Explicit current/superseded rank constraints must hold 100% of the time."""
    name = "superseded_rank_order"
    threshold = "== 1.0"
    if total <= 0:
        return gate_result(name, threshold, None, "n/a", "無 rank_constraints 案例可供判定")
    rate = held / total
    observed = round(rate, 6)
    status: GateStatus = "pass" if held == total else "fail"
    detail = f"{held}/{total} 條排序約束成立 ({observed:.4f})"
    return gate_result(name, threshold, observed, status, detail)


def evaluate_eval_gates(
    *,
    partition: str,
    manual_metrics: Mapping[str, Any] | None,
    auto_metrics: Mapping[str, Any] | None,
    baseline_recall: float | None,
    baseline_sha256: str | None = None,
    baseline_partition: str | None = None,
    baseline_metric: str = "group_recall@5",
) -> list[dict[str, Any]]:
    """Compute all spec 8.6 scoring gates from manual and/or auto evaluation summaries."""
    manual_new = (manual_metrics or {}).get("new_search") or {}
    current_recall = manual_new.get("group_recall@5")

    gates = [
        evaluate_manual_recall_drop(
            partition=partition,
            current_recall=current_recall,
            baseline_recall=baseline_recall,
            baseline_sha256=baseline_sha256,
            baseline_partition=baseline_partition,
            baseline_metric=baseline_metric,
        )
    ]

    if auto_metrics is None:
        gates.extend([
            gate_result("negative_false_injection", "== 0", None, "n/a", "本次未執行 auto 模式評估"),
            gate_result("positive_prompt_hit_rate", ">= 0.80", None, "n/a", "本次未執行 auto 模式評估"),
            gate_result("prompt_level_clean_precision", "== 1.0", None, "n/a", "本次未執行 auto 模式評估"),
        ])
    else:
        gates.extend([
            evaluate_negative_false_injection(
                int(auto_metrics["negative_false_injections"]),
                negative_cases=int(auto_metrics["negatives"]),
            ),
            evaluate_positive_prompt_hit_rate(
                int(auto_metrics["positive_hits"]),
                int(auto_metrics["positives"]),
            ),
            evaluate_prompt_level_clean_precision(
                int(auto_metrics["clean_injected_cases"]),
                int(auto_metrics["injected_cases"]),
            ),
        ])

    rank_held = int(manual_new.get("rank_constraints_held", 0)) + int((auto_metrics or {}).get("rank_constraints_held", 0))
    rank_total = int(manual_new.get("rank_constraints_total", 0)) + int((auto_metrics or {}).get("rank_constraints_total", 0))
    gates.append(evaluate_superseded_rank_order(rank_held, rank_total))
    return gates
