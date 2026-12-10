"""Offline auto-hint simulation and scoring on a frozen dataset (spec 8.5, 8.6)."""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from agent_context.evalkit.cases import Case
from agent_context.evalkit.gates import constraint_holds
from agent_context.hooks.inject import context_length, eligible_hints, render_hint
from agent_context.hooks.prompt import _prompt_skip_reason
from agent_context.hooks.settings import HintConfig
from agent_context.query.context import ProjectContext
from agent_context.query.engine import SearchFilters, SearchResult, _rep_cte, run_search
from agent_context.query.ranker import RankerConfig
from agent_context.query.snapshot import Freshness


def _auto_group_labels(conn: sqlite3.Connection, context: ProjectContext, canonical: frozenset[str]) -> dict[str, str]:
    """content_group_id -> `source_root_id/relative_path` of its auto-eligible representative."""
    cte, params = _rep_cte(
        scope="default", mode="auto", source_kinds=None, project_ids=context.project_ids, canonical_root_ids=canonical
    )
    rows = conn.execute(f"{cte} SELECT content_group_id, source_root_id, relative_path FROM rep WHERE rn = 1", params)
    return {group: f"{root}/{relative}" for group, root, relative in rows}


def _choose_hints(results: list[SearchResult], cfg: HintConfig) -> tuple[list[SearchResult], list[dict[str, Any]]]:
    """Apply the same eligibility and cap rules as hooks/prompt.py::_choose (fresh session: no dedup)."""
    eligible, rejected = eligible_hints(results, cfg)
    reasons = {(r.source_root_id, r.relative_path): r.reason for r in rejected}
    sections: list[str] = []
    chosen: list[SearchResult] = []
    outcome: dict[tuple[str, str], tuple[bool, str | None]] = {}
    for r in eligible:
        ident = (r.source_root_id, r.relative_path)
        if len(sections) >= cfg.max_hints:
            outcome[ident] = (False, "max_hints")
            continue
        text = render_hint(r, cfg)
        if context_length([*sections, text]) > cfg.max_total_chars:
            outcome[ident] = (False, "too_long")
            continue
        sections.append(text)
        chosen.append(r)
        outcome[ident] = (True, None)

    candidates = []
    for r in results:
        ident = (r.source_root_id, r.relative_path)
        accepted, reason = outcome.get(ident, (False, reasons.get(ident)))
        candidates.append({
            "content_group_id": r.content_group_id,
            "source_root_id": r.source_root_id,
            "relative_path": r.relative_path,
            "score": r.score,
            "accepted": accepted,
            "reject_reason": reason,
        })
    return chosen, candidates


def score_auto_case(
    conn: sqlite3.Connection,
    case: Case,
    freshness: Freshness,
    canonical: frozenset[str],
    ranker: RankerConfig,
    hint_cfg: HintConfig,
    scored_at: datetime,
) -> dict[str, Any]:
    """Simulate auto-hint selection for one auto case without touching repo config or session state."""
    raw = case.project_context or {"source": "none", "project_ids": [], "trusted": False}
    context = ProjectContext(raw["source"], frozenset(raw["project_ids"]), raw["trusted"])
    labels = _auto_group_labels(conn, context, canonical)
    skip_reason = _prompt_skip_reason(case.prompt, hint_cfg)

    if skip_reason is not None:
        search_groups: list[str] = []
        injected_groups: list[str] = []
        candidates: list[dict[str, Any]] = []
        like_truncated = False
    else:
        response = run_search(
            conn,
            query=case.prompt,
            project_context=context,
            scope="default",
            filters=SearchFilters(),
            limit=hint_cfg.search_limit,
            mode="auto",
            freshness=freshness,
            canonical_root_ids=canonical,
            ranker=ranker,
            now=scored_at,
        )
        chosen, candidates = _choose_hints(response.results, hint_cfg)
        search_groups = [r.content_group_id for r in response.results]
        injected_groups = [r.content_group_id for r in chosen]
        like_truncated = response.like_truncated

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
        "prompt": case.prompt,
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


def summarize_auto_cases(records: list[dict[str, Any]], hint_cfg: HintConfig) -> dict[str, Any]:
    """Compute aggregate spec 8.6 auto metrics and package per-case results."""
    positives = [c for c in records if c["is_positive"]]
    negatives = [c for c in records if not c["is_positive"]]
    pos_hits = sum(1 for c in positives if c["hit"])
    neg_false = sum(1 for c in negatives if c["false_injection"])
    injected = [c for c in records if c["injected_groups"]]
    clean_injected = sum(1 for c in injected if c["clean_injection"])
    constraints = [held for c in records for held in c["rank_constraints_held"]]

    return {
        "hint_version": hint_cfg.hint_version,
        "metrics": {
            "cases_scored": len(records),
            "positives": len(positives),
            "negatives": len(negatives),
            "positive_hits": pos_hits,
            "positive_prompt_hit_rate": pos_hits / len(positives) if positives else None,
            "negative_false_injections": neg_false,
            "injected_cases": len(injected),
            "clean_injected_cases": clean_injected,
            "prompt_level_clean_precision": clean_injected / len(injected) if injected else None,
            "must_not_inject_violations": sum(1 for c in records if c["must_not_inject_violations"]),
            "rank_constraints_total": len(constraints),
            "rank_constraints_held": sum(constraints),
            "rank_constraints_pass_rate": sum(constraints) / len(constraints) if constraints else None,
            "skipped_cases": sum(1 for c in records if c["skip_reason"] is not None),
            "like_truncated_cases": sum(1 for c in records if c["like_truncated"]),
        },
        "cases": records,
    }
