"""Offline comparison of manual search and the rg baseline on a frozen dataset (Plan 3 Task 11).

Scoring depends only on the dataset (manifest.scored_at, the frozen index, config and cases). The
run time appears in the result file name and header only. Everything this module creates is
private: it runs under umask 077. The frozen dataset is never opened directly: opening a WAL-mode
database creates -wal/-shm files beside it, so each run copies the verified index into its own
private temporary directory under workdir and opens that copy. The dataset directory gains only
results/.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import yaml

from agent_context.evalkit.autoeval import score_auto_case, summarize_auto_cases
from agent_context.evalkit.baseline import rg_baseline
from agent_context.evalkit.cases import Case, load_cases
from agent_context.evalkit.gates import constraint_holds, evaluate_eval_gates
from agent_context.hooks.settings import load_hint_config
from agent_context.query.context import ProjectContext
from agent_context.query.engine import SearchFilters, _rep_cte, run_search
from agent_context.query.ranker import load_ranker_config, ranker_version
from agent_context.query.snapshot import Freshness
from agent_context.runtime.statefiles import SYSTEM_CLOCK, Clock
from agent_context.store import schema

TOP_K = 5
SYSTEMS = ("new_search", "rg_baseline")
EVAL_MODES = ("manual", "auto")
LAYERS = [
    {"layer": "query parser、policy／scope 過濾、代表文件、ranker", "verified": True, "note": "在索引快照上以 run_search 直接查詢"},
    {"layer": "ingest／frontmatter／chunker", "verified": False, "note": "原始 bytes 已保存供日後重新 ingest 比對；本次比較不使用 raw"},
    {"layer": "ownership resolver", "verified": False, "note": "使用快照內的 OwnershipResult 與案例保存的 project_context"},
    {"layer": "freshness、狀態目錄、MCP 傳輸", "verified": False, "note": "離線執行使用固定的 Freshness"},
]


@dataclass(frozen=True)
class RunReport:
    partition: str
    run_at: str
    manifest_sha256: str
    ranker_version: str
    scored_at: str
    layers: list[dict[str, Any]]
    metrics: dict[str, dict[str, Any]]
    cases: list[dict[str, Any]]
    not_evaluated: list[str]
    json_path: Path
    md_path: Path
    auto: dict[str, Any] | None = None
    gates: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "partition": self.partition, "run_at": self.run_at, "manifest_sha256": self.manifest_sha256,
            "ranker_version": self.ranker_version, "scored_at": self.scored_at, "layers": self.layers,
            "metrics": self.metrics, "cases": self.cases, "not_evaluated": self.not_evaluated,
        }
        if self.auto is not None:
            data["auto"] = self.auto
        if self.gates:
            data["gates"] = self.gates
        return data


def _score(case: Case, top5: list[str]) -> dict[str, Any]:
    expected = list(case.expected_content_groups)
    return {
        "top5": top5,
        "hit": any(g in top5 for g in expected) if expected else None,
        "expected_found": [g for g in expected if g in top5],
        "must_not_return_violations": [g for g in case.must_not_return if g in top5],
        "rank_constraints_held": [constraint_holds(top5, c) for c in case.rank_constraints],
    }


def _metrics(cases: list[dict[str, Any]], system: str) -> dict[str, Any]:
    scored = [c[system] for c in cases]
    positives = [(c, c[system]) for c in cases if c["expected_total"] > 0]
    hits = sum(1 for _, s in positives if s["hit"])
    expected_total = sum(c["expected_total"] for c, _ in positives)
    found = sum(len(s["expected_found"]) for _, s in positives)
    constraints = [held for s in scored for held in s["rank_constraints_held"]]
    return {
        "cases_scored": len(cases),
        "positives": len(positives),
        "hits": hits,
        "hit_rate@5": hits / len(positives) if positives else None,
        "expected_groups_total": expected_total,
        "expected_groups_found": found,
        "group_recall@5": found / expected_total if expected_total else None,
        "must_not_return_violations": sum(1 for s in scored if s["must_not_return_violations"]),
        "rank_constraints_total": len(constraints),
        "rank_constraints_held": sum(constraints),
        # Only new_search has a LIKE pass; a truncated pass depends on timing, so its scores are not reproducible.
        **({"like_truncated_cases": sum(1 for c in cases if c[system].get("like_truncated"))} if system == "new_search" else {}),
    }


def _ratio(value: float | None, num: int, den: int) -> str:
    return "n/a (0/0)" if value is None else f"{value:.3f} ({num}/{den})"


def _cell(value: bool | None) -> str:
    return "—" if value is None else ("是" if value else "否")


def _names(case: dict[str, Any], groups: list[str]) -> str:
    labels = case["group_labels"]
    return "<br>".join(labels.get(g, g) for g in groups) or "—"


def _fmt_observed(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def _markdown(report: RunReport) -> str:
    lines = [
        f"# 離線評估報告：{report.partition}", "",
        f"- 執行時間（只影響檔名與本標頭）：{report.run_at}",
        f"- manifest sha256：{report.manifest_sha256}",
        f"- ranker_version：{report.ranker_version}",
        f"- scored_at：{report.scored_at}", "",
        "## 涵蓋的層", "", "| 層 | 本次是否驗證 | 說明 |", "|---|---|---|",
        *(f"| {r['layer']} | {'是' if r['verified'] else '否'} | {r['note']} |" for r in report.layers), "",
    ]
    if "new_search" in report.metrics and "rg_baseline" in report.metrics:
        new, rg = report.metrics["new_search"], report.metrics["rg_baseline"]
        lines += [
            "## 指標", "", "分母：`hit_rate@5` 為計分的正例數；`group_recall@5` 為所有正例的預期 group 數總和；"
            "`must_not_return_violations` 為案例數。", "",
            "| 指標 | new_search | rg_baseline |", "|---|---|---|",
            f"| hit_rate@5 | {_ratio(new['hit_rate@5'], new['hits'], new['positives'])} | {_ratio(rg['hit_rate@5'], rg['hits'], rg['positives'])} |",
            f"| group_recall@5 | {_ratio(new['group_recall@5'], new['expected_groups_found'], new['expected_groups_total'])} | "
            f"{_ratio(rg['group_recall@5'], rg['expected_groups_found'], rg['expected_groups_total'])} |",
            f"| must_not_return_violations | {new['must_not_return_violations']}/{new['cases_scored']} | {rg['must_not_return_violations']}/{rg['cases_scored']} |",
            f"| rank_constraints 成立 | {new['rank_constraints_held']}/{new['rank_constraints_total']} | {rg['rank_constraints_held']}/{rg['rank_constraints_total']} |",
            "", "## 逐案差異", "", "| 案例 | hit@5 new | hit@5 rg | top-5 不同 | 預期 | 不得出現 | new top-5 | rg top-5 |", "|---|---|---|---|---|---|---|---|",
        ]
        for c in report.cases:
            new_s, rg_s = c["new_search"], c["rg_baseline"]
            lines.append(
                f"| {c['id']} | {_cell(new_s['hit'])} | {_cell(rg_s['hit'])} | {_cell(c['top5_differs'])} | "
                f"{_names(c, c['expected'])} | {_names(c, c['must_not_return'])} | "
                f"{_names(c, new_s['top5'])} | {_names(c, rg_s['top5'])} |"
            )
        truncated = [c["id"] for c in report.cases if c["new_search"]["like_truncated"]]
        if truncated:
            lines += [
                "", "## LIKE 逾時截斷", "",
                "下列案例的 LIKE 階段被 manual_deadline_ms 截斷，結果取決於執行時的速度，不可重現，不應拿來比較："
                + ", ".join(truncated),
            ]
    if report.auto is not None:
        am = report.auto["metrics"]
        lines += [
            "", "## Auto 模式評估", "",
            f"- hint_version：{report.auto['hint_version']}", "",
            "| 指標 | 數值 |", "|---|---|",
            f"| cases_scored | {am['cases_scored']} (正例 {am['positives']} / 負例 {am['negatives']}) |",
            f"| positive_prompt_hit_rate | {_ratio(am['positive_prompt_hit_rate'], am['positive_hits'], am['positives'])} |",
            f"| negative_false_injections | {am['negative_false_injections']}/{am['negatives']} |",
            f"| prompt_level_clean_precision | {_ratio(am['prompt_level_clean_precision'], am['clean_injected_cases'], am['injected_cases'])} |",
            f"| must_not_inject_violations | {am['must_not_inject_violations']}/{am['cases_scored']} |",
            f"| rank_constraints 成立 | {am['rank_constraints_held']}/{am['rank_constraints_total']} |",
            f"| skipped_cases | {am['skipped_cases']} |",
            "", "| 案例 | 類型 | 略過 | 命中 | 乾淨注入 | 違反 must_not_inject | 預期 | 不得注入 | 注入結果 |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for c in report.auto["cases"]:
            kind = "正例" if c["is_positive"] else "負例"
            skip = c["skip_reason"] or "—"
            viol = "是" if c["must_not_inject_violations"] else "否"
            lines.append(
                f"| {c['id']} | {kind} | {skip} | {_cell(c['hit'])} | {_cell(c['clean_injection'])} | "
                f"{viol} | {_names(c, c['expected'])} | {_names(c, c['must_not_inject'])} | {_names(c, c['injected_groups'])} |"
            )
        auto_truncated = [c["id"] for c in report.auto["cases"] if c["like_truncated"]]
        if auto_truncated:
            lines += [
                "", "## Auto LIKE 逾時截斷", "",
                "下列 auto 案例的 LIKE 階段被 manual_deadline_ms 截斷：" + ", ".join(auto_truncated),
            ]
    if report.gates:
        lines += [
            "", "## 門檻判定 (Gates)", "",
            "| 門檻 | 條件 | 觀測值 | 狀態 | 說明 |", "|---|---|---|---|---|",
            *(
                f"| {g['name']} | {g['threshold']} | {_fmt_observed(g['observed'])} | {g['status']} | {g['detail']} |"
                for g in report.gates
            ),
        ]
    if report.not_evaluated:
        label = "auto 案例本次不計分：" if report.auto is None and "new_search" in report.metrics else "未評估案例："
        lines += ["", "## 未評估", "", label + ", ".join(report.not_evaluated)]
    return "\n".join(lines) + "\n"


def _normalize_modes(modes: Sequence[str]) -> tuple[str, ...]:
    ordered = tuple(dict.fromkeys(modes))
    if not ordered or any(m not in EVAL_MODES for m in ordered):
        raise ValueError(f"modes must be a non-empty subset of {EVAL_MODES}, got {modes!r}")
    return ordered


@dataclass(frozen=True)
class BaselineInfo:
    recall: float | None
    sha256: str
    partition: str | None
    metric: str = "group_recall@5"


def _load_baseline_recall(baseline: Path | None, partition: str) -> BaselineInfo | None:
    if baseline is None:
        return None
    raw_bytes = Path(baseline).read_bytes()
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid baseline report JSON ({baseline}): {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"baseline report must be a JSON object: {baseline}")
    base_partition = data.get("partition")
    if base_partition is not None and not isinstance(base_partition, str):
        raise ValueError(f"baseline report partition must be a string or null, got {base_partition!r}")
    if partition == "holdout" and base_partition not in (None, "holdout"):
        raise ValueError(f"baseline report partition must be 'holdout', got {base_partition!r}")
    metrics = data.get("metrics")
    if not isinstance(metrics, dict) or not isinstance(metrics.get("new_search"), dict):
        raise ValueError(f"baseline report is missing metrics.new_search: {baseline}")
    recall = metrics["new_search"].get("group_recall@5")
    if recall is not None:
        if isinstance(recall, bool) or not isinstance(recall, (int, float)):
            raise ValueError(f"baseline group_recall@5 must be a finite number in [0, 1] or null, got {recall!r}")
        recall_val = float(recall)
        if not math.isfinite(recall_val) or recall_val < 0.0 or recall_val > 1.0:
            raise ValueError(f"baseline group_recall@5 must be a finite number in [0, 1] or null, got {recall!r}")
    else:
        recall_val = None
    return BaselineInfo(recall=recall_val, sha256=sha256, partition=base_partition, metric="group_recall@5")


def run_eval(
    dataset_dir: Path,
    *,
    partition: Literal["calibration", "holdout"],
    workdir: Path,
    clock: Clock = SYSTEM_CLOCK,
    modes: Sequence[str] = ("manual",),
    baseline: Path | None = None,
) -> RunReport:
    selected_modes = _normalize_modes(modes)
    baseline_info = _load_baseline_recall(baseline, partition)
    previous_umask = os.umask(0o077)
    try:
        return _run(dataset_dir, partition, workdir, clock, selected_modes, baseline_info)
    finally:
        os.umask(previous_umask)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _verify_frozen_files(dataset_dir: Path, manifest: dict[str, Any]) -> None:
    """The dataset must hold exactly the files the manifest lists, each still at its frozen hash.

    A missing or modified file counts as changed. A file the manifest does not list counts as changed
    too (a stale -wal could otherwise be replayed into the index); manifest.yaml itself and the raw/
    and results/ subtrees are not frozen files and are skipped."""
    changed = []
    for name, expected in manifest["files"].items():
        path = dataset_dir / name
        if not path.is_file() or _sha256_file(path) != expected:
            changed.append(name)
    for path in dataset_dir.rglob("*"):
        relative = path.relative_to(dataset_dir)
        if relative.parts[0] in ("raw", "results") or relative == Path("manifest.yaml") or not path.is_file():
            continue
        if relative.as_posix() not in manifest["files"]:
            changed.append(relative.as_posix())
    if changed:
        raise ValueError("dataset files changed since freeze: " + ", ".join(sorted(changed)))


def _copy_verified_index(dataset_dir: Path, manifest: dict[str, Any], target_dir: Path) -> Path:
    copy = target_dir / "index.sqlite3"
    shutil.copyfile(dataset_dir / "index.sqlite3", copy)
    if _sha256_file(copy) != manifest["files"]["index.sqlite3"]:
        raise ValueError("dataset files changed since freeze: index.sqlite3")
    return copy


def _remove_index_copy(index_dir: Path) -> None:
    """The copy holds the whole index, so a cleanup failure is raised, never ignored."""
    try:
        shutil.rmtree(index_dir)
    except OSError as exc:
        raise OSError(f"could not remove the temporary index copy at {index_dir}; remove it manually: {exc}") from exc


def _run(
    dataset_dir: Path,
    partition: str,
    workdir: Path,
    clock: Clock,
    modes: tuple[str, ...],
    baseline_info: BaselineInfo | None,
) -> RunReport:
    manifest_bytes = (dataset_dir / "manifest.yaml").read_bytes()
    manifest = yaml.safe_load(manifest_bytes)
    _verify_frozen_files(dataset_dir, manifest)
    cases = [c for c in load_cases(dataset_dir / "cases.yaml") if c.partition == partition]
    scored_at = datetime.fromisoformat(manifest["scored_at"])
    canonical = frozenset(manifest["canonical_root_ids"])
    freshness = Freshness(
        observed_state="frozen_snapshot", reason=None, index_generation=manifest["index_generation"],
        last_clean_generation=manifest["last_clean_generation"], last_reconcile_completed_at=None,
        pending_work=None, stale=False,
    )
    ranker = load_ranker_config(dataset_dir / "config")
    hint_cfg = load_hint_config(dataset_dir / "config") if "auto" in modes else None
    records: list[dict[str, Any]] = []
    auto_records: list[dict[str, Any]] = []
    # mkdtemp creates the directory 0700; the copy and its -wal/-shm sidecars are 0600 under run_eval's umask.
    index_dir = Path(tempfile.mkdtemp(prefix="index-", dir=workdir))
    try:
        conn = schema.open_reader(_copy_verified_index(dataset_dir, manifest, index_dir))
        try:
            conn.execute("BEGIN")
            if "manual" in modes:
                for case in (c for c in cases if c.mode == "manual"):
                    records.append(_score_case(conn, case, workdir, freshness, canonical, ranker, scored_at))
            if "auto" in modes:
                assert hint_cfg is not None
                for case in (c for c in cases if c.mode == "auto"):
                    auto_records.append(score_auto_case(conn, case, freshness, canonical, ranker, hint_cfg, scored_at))
        finally:
            conn.close()
    except BaseException as error:
        # Keep the original error; a failed cleanup is reported as a note on it.
        try:
            _remove_index_copy(index_dir)
        except OSError as cleanup_error:
            error.add_note(str(cleanup_error))
        raise
    _remove_index_copy(index_dir)

    run_at = clock.now()
    manual_metrics = {system: _metrics(records, system) for system in SYSTEMS} if "manual" in modes else {}
    auto_report = summarize_auto_cases(auto_records, hint_cfg) if "auto" in modes and hint_cfg is not None else None
    include_gates = "auto" in modes or baseline_info is not None
    gates = (
        evaluate_eval_gates(
            partition=partition,
            manual_metrics=manual_metrics or None,
            auto_metrics=auto_report["metrics"] if auto_report is not None else None,
            baseline_recall=baseline_info.recall if baseline_info is not None else None,
            baseline_sha256=baseline_info.sha256 if baseline_info is not None else None,
            baseline_partition=baseline_info.partition if baseline_info is not None else None,
            baseline_metric=baseline_info.metric if baseline_info is not None else "group_recall@5",
        )
        if include_gates
        else []
    )
    report = RunReport(
        partition=partition, run_at=run_at.isoformat(), manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
        ranker_version=ranker_version(ranker), scored_at=manifest["scored_at"], layers=LAYERS,
        metrics=manual_metrics, cases=records,
        not_evaluated=[c.id for c in cases if c.mode not in modes],
        json_path=Path(), md_path=Path(),
        auto=auto_report, gates=gates,
    )
    results = dataset_dir / "results"
    results.mkdir(mode=0o700, exist_ok=True)
    stamp = run_at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    json_path, md_path = results / f"{stamp}-{partition}.json", results / f"{stamp}-{partition}.md"
    report = RunReport(**{**report.__dict__, "json_path": json_path, "md_path": md_path})
    json_path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(_markdown(report), encoding="utf-8")
    return report


def _score_case(
    conn: sqlite3.Connection, case: Case, workdir: Path, freshness: Freshness, canonical: frozenset[str],
    ranker: Any, scored_at: datetime,
) -> dict[str, Any]:
    raw = case.project_context or {"source": "none", "project_ids": [], "trusted": False}
    context = ProjectContext(raw["source"], frozenset(raw["project_ids"]), raw["trusted"])
    response = run_search(
        conn, query=case.prompt, project_context=context, scope="default", filters=SearchFilters(), limit=TOP_K,
        mode="manual", freshness=freshness, canonical_root_ids=canonical, ranker=ranker, now=scored_at,
    )
    new_top = [r.content_group_id for r in response.results]
    labels = _group_labels(conn, context, canonical)
    with tempfile.TemporaryDirectory(dir=workdir) as chunk_dir:
        rg_top = rg_baseline(conn, case, Path(chunk_dir), TOP_K, canonical_root_ids=canonical)
    new_score = {**_score(case, new_top), "scores": [r.score for r in response.results], "like_truncated": response.like_truncated}
    return {
        "id": case.id, "prompt": case.prompt, "expected_total": len(case.expected_content_groups),
        "expected": list(case.expected_content_groups), "must_not_return": list(case.must_not_return),
        "group_labels": labels,
        "new_search": new_score, "rg_baseline": _score(case, rg_top), "top5_differs": new_top != rg_top,
    }


def _group_labels(conn: sqlite3.Connection, context: ProjectContext, canonical: frozenset[str]) -> dict[str, str]:
    """content_group_id -> `source_root_id/relative_path` of its eligible representative for this case.
    A group with no eligible representative is absent, so the report falls back to the id."""
    cte, params = _rep_cte(
        scope="default", mode="manual", source_kinds=None, project_ids=context.project_ids, canonical_root_ids=canonical
    )
    rows = conn.execute(f"{cte} SELECT content_group_id, source_root_id, relative_path FROM rep WHERE rn = 1", params)
    return {group: f"{root}/{relative}" for group, root, relative in rows}
