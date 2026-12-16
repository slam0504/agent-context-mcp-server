"""Read-only calibration auto_hint diagnostics CLI with spec 8.5 holdout guardrails."""
from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
from typing import Any

import yaml

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from agent_context.evalkit.autoeval import _auto_group_labels, _choose_hints, summarize_auto_cases
from agent_context.evalkit.cases import Case, load_cases
from agent_context.evalkit.gates import (
    constraint_holds,
    evaluate_negative_false_injection,
    evaluate_positive_prompt_hit_rate,
    evaluate_prompt_level_clean_precision,
    evaluate_superseded_rank_order,
)
from agent_context.evalkit.run import _verify_frozen_files
from agent_context.hooks.prompt import _prompt_skip_reason
from agent_context.hooks.settings import HintConfig, load_hint_config
from agent_context.query.context import ProjectContext
from agent_context.query.engine import SearchFilters, SearchResult, run_search
from agent_context.query.parser import _is_cjk, parse_query
from agent_context.query.ranker import load_ranker_config, ranker_version
from agent_context.query.snapshot import Freshness

ALLOWED_PARTITION = "calibration"
REVIEWED_SHADOW_NEGATIVES_REQUIRED = 60
SWEEP_MIN_COVERAGE_GRID = (0.2, 0.3, 0.4, 0.5, 0.6)
SWEEP_MIN_SCORE_GRID = (1.0, 1.5, 2.0, 2.5)


def _sanitize_source_label(label: str) -> str:
    cleaned = re.sub(r"(?<=/)-(?:Users|home|private|var|tmp)-[^/]+(?=/|$)", "<claude-slug>", label)
    if cleaned.startswith("/"):
        cleaned = "<redacted-abs-path>"
    return cleaned


def _snapshot_tree(root: Path) -> dict[str, dict[str, Any]]:
    """Capture directory permissions and file permissions + SHA-256 digests under root."""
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


def _is_inside_or_same(candidate: Path, root: Path) -> bool:
    return candidate == root or root in candidate.parents


def _out_points_inside_frozen(raw_out_arg: Path, raw_frozen_arg: Path, resolved_frozen: Path) -> bool:
    raw_out = Path(os.path.abspath(raw_out_arg))
    raw_frozen = Path(os.path.abspath(raw_frozen_arg))
    resolved_out = raw_out_arg.resolve(strict=False)
    return any(
        _is_inside_or_same(cand, target)
        for cand in (raw_out, resolved_out)
        for target in (raw_frozen, resolved_frozen)
    )


def _collect_inodes(path: Path) -> set[tuple[int, int]]:
    inodes: set[tuple[int, int]] = set()
    for stat_fn in (os.lstat, os.stat):
        try:
            st = stat_fn(path)
            inodes.add((st.st_dev, st.st_ino))
        except OSError:
            pass
    return inodes


def _out_shares_inode_with_frozen(out_path: Path, frozen_dir: Path) -> bool:
    if not os.path.lexists(out_path):
        return False
    frozen_inodes: set[tuple[int, int]] = set()
    for entry in (frozen_dir, *frozen_dir.rglob("*")):
        frozen_inodes.update(_collect_inodes(entry))
    return bool(_collect_inodes(out_path) & frozen_inodes)


def _assert_frozen_tree_unchanged(
    frozen_dir: Path,
    manifest: dict[str, Any],
    before_tree: dict[str, dict[str, Any]],
) -> None:
    _verify_frozen_files(frozen_dir, manifest)
    after_tree = _snapshot_tree(frozen_dir)
    if after_tree != before_tree or any(
        rel.endswith(("-wal", "-shm", "-journal")) for rel in after_tree["files"]
    ):
        raise RuntimeError("frozen dataset tree changed during read-only diagnostics")


def _score_from_results(
    case: Case,
    skip_reason: str | None,
    results: list[SearchResult],
    like_truncated: bool,
    labels: dict[str, str],
    hint_cfg: HintConfig,
) -> dict[str, Any]:
    if skip_reason is not None:
        search_groups: list[str] = []
        injected_groups: list[str] = []
        candidates: list[dict[str, Any]] = []
    else:
        chosen, candidates = _choose_hints(results, hint_cfg)
        search_groups = [r.content_group_id for r in results]
        injected_groups = [r.content_group_id for r in chosen]

    is_positive = bool(case.expected_content_groups)
    banned = set(case.must_not_inject)
    allowed = set(case.expected_content_groups) - banned
    violations = [g for g in injected_groups if g in banned]

    hit = any(g in allowed for g in injected_groups) if is_positive else None
    false_injection = None if is_positive else bool(injected_groups)
    clean_injection = all(g in allowed for g in injected_groups) if injected_groups else None
    rank_held = [
        constraint_holds(search_groups, c) and (not injected_groups or constraint_holds(injected_groups, c))
        for c in case.rank_constraints
    ]

    return {
        "id": case.id,
        "is_positive": is_positive,
        "expected": list(case.expected_content_groups),
        "must_not_inject": list(case.must_not_inject),
        "group_labels": labels,
        "skip_reason": skip_reason,
        "search_groups": search_groups,
        "injected_groups": injected_groups,
        "hit": hit,
        "false_injection": false_injection,
        "clean_injection": clean_injection,
        "must_not_inject_violations": violations,
        "rank_constraints_held": rank_held,
        "candidates": candidates,
        "like_truncated": like_truncated,
    }


def _diagnose_missed_positive(
    case: Case,
    skip_reason: str | None,
    results: list[SearchResult],
    like_truncated: bool,
    labels: dict[str, str],
    candidates: list[dict[str, Any]],
    hint_cfg: HintConfig,
) -> dict[str, Any]:
    parsed = parse_query(case.prompt, "auto")
    cjk_fragments = [f for f in parsed.fragments if f.kind == "cjk"]
    ascii_fragments = [f for f in parsed.fragments if f.kind == "word"]
    cjk_gram_count = sum(1 for gram in parsed.coverage_grams if any(_is_cjk(ch) for ch in gram))
    skipped_cjk_count = sum(1 for f in cjk_fragments if f.route == "skipped")

    allowed = set(case.expected_content_groups) - set(case.must_not_inject)
    cand_reason = {
        (c["content_group_id"], c["source_root_id"], c["relative_path"]): c["reject_reason"]
        for c in candidates
    }

    expected_rank: int | None = None
    target_result: SearchResult | None = None
    for idx, res in enumerate(results, start=1):
        if res.content_group_id in allowed:
            expected_rank = idx
            target_result = res
            break

    observed_coverage: float | None = None
    observed_score: float | None = None
    first_reject_reason: str | None = None
    unretrieved_note: str | None = None

    if skip_reason is not None:
        primary_cause = f"prompt_skipped:{skip_reason}"
        first_reject_reason = skip_reason
    elif target_result is not None:
        observed_coverage = float(target_result.score_breakdown.get("coverage", {}).get("normalized", 0.0))
        observed_score = float(target_result.score)
        key = (target_result.content_group_id, target_result.source_root_id, target_result.relative_path)
        first_reject_reason = cand_reason.get(key)
        primary_cause = first_reject_reason or "filtered_candidate"
    else:
        if cjk_gram_count > 0 or skipped_cjk_count > 0:
            if parsed.fts_match is None and not parsed.like_patterns:
                primary_cause = "cjk_short_fragment_skipped"
            else:
                primary_cause = "cjk_query_target_not_in_top_k"
                unretrieved_note = (
                    "target group absent from top-K search results "
                    "(may reflect CJK phrase segmentation, scope/policy filter, or candidate ranking)"
                )
        elif parsed.fts_match is None and not parsed.like_patterns:
            primary_cause = "no_searchable_fragments"
        else:
            primary_cause = "unretrieved_by_fts_or_scope"

    return {
        "case_id": case.id,
        "primary_cause": primary_cause,
        "expected_content_groups": list(case.expected_content_groups),
        "expected_source_labels": [_sanitize_source_label(labels[g]) for g in case.expected_content_groups if g in labels],
        "search_candidate_count": len(results),
        "expected_rank_in_search": expected_rank,
        "like_truncated": like_truncated,
        "coverage_diagnosis": {
            "coverage_gram_denominator": len(parsed.coverage_grams),
            "cjk_gram_count": cjk_gram_count,
            "ascii_gram_count": len(parsed.coverage_grams) - cjk_gram_count,
            "cjk_fragment_count": len(cjk_fragments),
            "ascii_token_count": len(ascii_fragments),
            "fts_fragment_count": sum(1 for f in parsed.fragments if f.route == "fts"),
            "like_fragment_count": sum(1 for f in parsed.fragments if f.route == "like"),
            "skipped_fragment_count": sum(1 for f in parsed.fragments if f.route == "skipped"),
            "skipped_cjk_fragment_count": skipped_cjk_count,
            "fragments_truncated": parsed.fragments_truncated,
            "char_truncated": parsed.truncated,
            "observed_coverage": round(observed_coverage, 6) if observed_coverage is not None else None,
            "min_coverage": hint_cfg.min_coverage,
            "observed_score": round(observed_score, 6) if observed_score is not None else None,
            "min_score": hint_cfg.min_score,
            "first_reject_reason": first_reject_reason,
            "unretrieved_note": unretrieved_note,
        },
    }


def _sweep_thresholds(
    cached_runs: list[tuple[Case, str | None, list[SearchResult], bool, dict[str, str]]],
    base_cfg: HintConfig,
) -> list[dict[str, Any]]:
    cov_grid = sorted({*SWEEP_MIN_COVERAGE_GRID, base_cfg.min_coverage})
    score_grid = sorted({*SWEEP_MIN_SCORE_GRID, base_cfg.min_score})
    rows: list[dict[str, Any]] = []
    for mc in cov_grid:
        for ms in score_grid:
            trial_cfg = replace(base_cfg, min_coverage=mc, min_score=ms)
            records = [
                _score_from_results(case, skip_reason, results, like_trunc, labels, trial_cfg)
                for case, skip_reason, results, like_trunc, labels in cached_runs
            ]
            metrics = summarize_auto_cases(records, trial_cfg)["metrics"]
            rows.append({
                "min_coverage": mc,
                "min_score": ms,
                "is_frozen_config": mc == base_cfg.min_coverage and ms == base_cfg.min_score,
                "positives": metrics["positives"],
                "positive_hits": metrics["positive_hits"],
                "positive_prompt_hit_rate": metrics["positive_prompt_hit_rate"],
                "negatives": metrics["negatives"],
                "negative_false_injections": metrics["negative_false_injections"],
                "injected_cases": metrics["injected_cases"],
                "clean_injected_cases": metrics["clean_injected_cases"],
                "prompt_level_clean_precision": metrics["prompt_level_clean_precision"],
            })
    return rows


def _build_activation_gaps(metrics: dict[str, Any]) -> dict[str, Any]:
    positives = int(metrics["positives"])
    pos_hits = int(metrics["positive_hits"])
    negatives = int(metrics["negatives"])
    neg_false = int(metrics["negative_false_injections"])
    clean_injected = int(metrics["clean_injected_cases"])
    injected = int(metrics["injected_cases"])
    rank_held = int(metrics["rank_constraints_held"])
    rank_total = int(metrics["rank_constraints_total"])

    hit_gate = evaluate_positive_prompt_hit_rate(pos_hits, positives)
    neg_gate = evaluate_negative_false_injection(neg_false, negative_cases=negatives)
    prec_gate = evaluate_prompt_level_clean_precision(clean_injected, injected)
    rank_gate = evaluate_superseded_rank_order(rank_held, rank_total)

    hit_rate = metrics["positive_prompt_hit_rate"]
    gap_to_hit_target = round(max(0.0, 0.80 - float(hit_rate)), 6) if hit_rate is not None else None

    if rank_total <= 0:
        rank_gap_reason = "missing_rank_constraints"
    elif rank_held < rank_total:
        rank_gap_reason = "failed_rank_constraints"
    else:
        rank_gap_reason = "satisfied"

    return {
        "positive_hit_rate_gate": {
            "status": hit_gate["status"],
            "threshold": hit_gate["threshold"],
            "observed": hit_gate["observed"],
            "positive_hits": pos_hits,
            "positives": positives,
            "gap_to_target": gap_to_hit_target,
        },
        "negative_false_injection_gate": {
            "status": neg_gate["status"],
            "threshold": neg_gate["threshold"],
            "observed": neg_gate["observed"],
            "negatives": negatives,
        },
        "prompt_level_clean_precision_gate": {
            "status": prec_gate["status"],
            "threshold": prec_gate["threshold"],
            "observed": prec_gate["observed"],
        },
        "reviewed_shadow_negatives_required": REVIEWED_SHADOW_NEGATIVES_REQUIRED,
        "reviewed_shadow_negatives_available": None,
        "reviewed_shadow_negatives_status": "not_provided_in_frozen_dataset",
        "superseded_rank_pairs": {
            "status": rank_gate["status"],
            "threshold": rank_gate["threshold"],
            "held": rank_held,
            "total": rank_total,
            "gap": rank_gap_reason,
        },
        "fresh_holdout_required_before_tuning": True,
        "auto_hint_default_off": True,
    }


def _run_diagnostics(frozen_dir: Path, *, sweep_thresholds: bool) -> dict[str, Any]:
    manifest_bytes = (frozen_dir / "manifest.yaml").read_bytes()
    manifest = yaml.safe_load(manifest_bytes)
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()

    _verify_frozen_files(frozen_dir, manifest)
    before_tree = _snapshot_tree(frozen_dir)

    all_calibration = [c for c in load_cases(frozen_dir / "cases.yaml") if c.partition == ALLOWED_PARTITION]
    auto_cases = [c for c in all_calibration if c.mode == "auto"]
    manual_case_count = sum(1 for c in all_calibration if c.mode == "manual")

    ranker = load_ranker_config(frozen_dir / "config")
    hint_cfg = load_hint_config(frozen_dir / "config")
    current_ranker_version = ranker_version(ranker)
    scored_at = datetime.fromisoformat(manifest["scored_at"])
    canonical = frozenset(manifest["canonical_root_ids"])
    last_clean = manifest["last_clean_generation"]
    freshness = Freshness(
        observed_state="frozen_snapshot",
        reason=None,
        index_generation=int(manifest["index_generation"]),
        last_clean_generation=None if last_clean is None else int(last_clean),
        last_reconcile_completed_at=None,
        pending_work=None,
        stale=False,
    )

    db_uri = f"{(frozen_dir / 'index.sqlite3').resolve(strict=True).as_uri()}?mode=ro&immutable=1"
    conn = sqlite3.connect(db_uri, uri=True, isolation_level=None)
    pragma_query_only = False
    pragma_temp_store_memory = False
    cached_runs: list[tuple[Case, str | None, list[SearchResult], bool, dict[str, str]]] = []
    try:
        conn.execute("PRAGMA query_only=ON")
        pragma_query_only = bool(int(conn.execute("PRAGMA query_only").fetchone()[0]))
        if not pragma_query_only:
            raise RuntimeError("PRAGMA query_only did not enable read-only mode")
        conn.execute("PRAGMA temp_store=MEMORY")
        pragma_temp_store_memory = int(conn.execute("PRAGMA temp_store").fetchone()[0]) == 2
        if not pragma_temp_store_memory:
            raise RuntimeError("PRAGMA temp_store=MEMORY did not take effect")

        conn.execute("BEGIN")
        try:
            for case in auto_cases:
                raw_ctx = case.project_context or {"source": "none", "project_ids": [], "trusted": False}
                ctx = ProjectContext(
                    raw_ctx["source"],
                    frozenset(raw_ctx["project_ids"]),
                    bool(raw_ctx["trusted"]),
                )
                labels = _auto_group_labels(conn, ctx, canonical)
                skip_reason = _prompt_skip_reason(case.prompt, hint_cfg)
                if skip_reason is not None:
                    results: list[SearchResult] = []
                    like_truncated = False
                else:
                    response = run_search(
                        conn,
                        query=case.prompt,
                        project_context=ctx,
                        scope="default",
                        filters=SearchFilters(),
                        limit=hint_cfg.search_limit,
                        mode="auto",
                        freshness=freshness,
                        canonical_root_ids=canonical,
                        ranker=ranker,
                        now=scored_at,
                    )
                    results = response.results
                    like_truncated = response.like_truncated
                cached_runs.append((case, skip_reason, results, like_truncated, labels))
        finally:
            conn.execute("ROLLBACK")
    finally:
        conn.close()

    _assert_frozen_tree_unchanged(frozen_dir, manifest, before_tree)
    frozen_tree_unchanged = True

    scored_records: list[dict[str, Any]] = []
    missed_positives: list[dict[str, Any]] = []
    for case, skip_reason, results, like_truncated, labels in cached_runs:
        record = _score_from_results(case, skip_reason, results, like_truncated, labels, hint_cfg)
        scored_records.append(record)
        if record["is_positive"] and not record["hit"]:
            missed_positives.append(
                _diagnose_missed_positive(
                    case,
                    skip_reason,
                    results,
                    like_truncated,
                    labels,
                    record["candidates"],
                    hint_cfg,
                )
            )

    summary = summarize_auto_cases(scored_records, hint_cfg)
    metrics = summary["metrics"]

    cause_breakdown: dict[str, int] = {}
    for item in missed_positives:
        cause = item["primary_cause"]
        cause_breakdown[cause] = cause_breakdown.get(cause, 0) + 1

    report: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset_version": str(manifest.get("dataset_version", frozen_dir.name)),
        "manifest_sha256": manifest_sha256,
        "partition": ALLOWED_PARTITION,
        "frozen_ranker_version": str(manifest["ranker_version"]),
        "current_ranker_version": current_ranker_version,
        "hint_version": hint_cfg.hint_version,
        "hint_thresholds": {
            "min_score": hint_cfg.min_score,
            "min_coverage": hint_cfg.min_coverage,
            "min_authority": hint_cfg.min_authority,
            "max_gap_from_top": hint_cfg.max_gap_from_top,
            "max_hints": hint_cfg.max_hints,
            "max_total_chars": hint_cfg.max_total_chars,
            "min_prompt_chars": hint_cfg.min_prompt_chars,
            "search_limit": hint_cfg.search_limit,
        },
        "readonly_checks": {
            "uri_immutable": True,
            "pragma_query_only": pragma_query_only,
            "pragma_temp_store_memory": pragma_temp_store_memory,
            "single_readonly_rollback_tx": True,
            "frozen_tree_unchanged": frozen_tree_unchanged,
        },
        "calibration_case_counts": {
            "auto_cases": len(auto_cases),
            "manual_cases_excluded": manual_case_count,
        },
        "metrics": metrics,
        "missed_positive_count": len(missed_positives),
        "missed_cause_breakdown": dict(sorted(cause_breakdown.items())),
        "missed_positives": missed_positives,
        "activation_gaps_8_6": _build_activation_gaps(metrics),
    }
    if sweep_thresholds:
        report["threshold_sweep"] = _sweep_thresholds(cached_runs, hint_cfg)
    return report


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Read-only calibration auto_hint diagnostics with spec 8.5 holdout guardrails.",
        epilog=(
            "Example: python scripts/calibration_autohint_diag.py "
            "--frozen eval/local/real-c1-20261211-v2 --out .scratch/diag/calibration-report.json"
        ),
    )
    parser.add_argument("--frozen", type=Path, required=True, help="Path to frozen dataset directory.")
    parser.add_argument("--out", type=Path, required=True, help="Output JSON report path (outside --frozen).")
    parser.add_argument(
        "--partition",
        type=str,
        default=ALLOWED_PARTITION,
        help="Dataset partition to analyze (spec 8.5 guardrail permits only 'calibration').",
    )
    parser.add_argument(
        "--sweep-thresholds",
        action="store_true",
        default=False,
        help="Run in-memory (min_coverage, min_score) sensitivity sweep on calibration only.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    if args.partition != ALLOWED_PARTITION:
        print(
            f"error: partition {args.partition!r} rejected by spec 8.5 holdout isolation guardrail; "
            f"only {ALLOWED_PARTITION!r} is permitted",
            file=sys.stderr,
        )
        return 2

    try:
        frozen_dir = args.frozen.resolve(strict=True)
    except OSError as exc:
        print(f"error: frozen dataset directory unavailable: {exc.__class__.__name__}", file=sys.stderr)
        return 2
    if not frozen_dir.is_dir():
        print("error: --frozen must be a directory", file=sys.stderr)
        return 2

    if _out_points_inside_frozen(args.out, args.frozen, frozen_dir):
        print("error: --out must not point inside --frozen directory", file=sys.stderr)
        return 2

    out_path = args.out.resolve(strict=False)
    raw_out = Path(os.path.abspath(args.out))
    if _out_shares_inode_with_frozen(raw_out, frozen_dir) or _out_shares_inode_with_frozen(out_path, frozen_dir):
        print("error: --out must not share an inode with any file in --frozen directory", file=sys.stderr)
        return 2

    try:
        manifest = yaml.safe_load((frozen_dir / "manifest.yaml").read_bytes())
        _verify_frozen_files(frozen_dir, manifest)
        before_tree = _snapshot_tree(frozen_dir)
        report = _run_diagnostics(frozen_dir, sweep_thresholds=args.sweep_thresholds)
    except Exception as exc:
        print(f"error: calibration diagnostics failed: {exc}", file=sys.stderr)
        return 1

    payload = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    previous_umask = os.umask(0o077)
    tmp_path_str: str | None = None
    fd: int | None = None
    try:
        out_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp_path_str = tempfile.mkstemp(prefix=".cal-diag-", suffix=".tmp", dir=out_path.parent)
        os.fchmod(fd, 0o600)
        encoded = payload.encode("utf-8")
        view = memoryview(encoded)
        written = 0
        while written < len(encoded):
            written += os.write(fd, view[written:])
        os.fsync(fd)
        os.close(fd)
        fd = None
        os.replace(tmp_path_str, out_path)
        tmp_path_str = None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_path_str is not None:
            try:
                os.unlink(tmp_path_str)
            except OSError:
                pass
        os.umask(previous_umask)

    try:
        _assert_frozen_tree_unchanged(frozen_dir, manifest, before_tree)
    except Exception as exc:
        print(f"error: post-write frozen verification failed: {exc}", file=sys.stderr)
        return 1

    summary = {
        "dataset_version": report["dataset_version"],
        "partition": report["partition"],
        "readonly_checks": report["readonly_checks"],
        "metrics": report["metrics"],
        "missed_positive_count": report["missed_positive_count"],
        "missed_cause_breakdown": report["missed_cause_breakdown"],
        "activation_gaps_8_6": report["activation_gaps_8_6"],
    }
    if "threshold_sweep" in report:
        summary["threshold_sweep_points"] = len(report["threshold_sweep"])
    print(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
