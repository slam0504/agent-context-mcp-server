"""Deterministic, versioned linear ranker over search candidates (spec 7.4). Pure functions; no DB."""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_context.config.loader import (
    ConfigError,
    _reject_unknown_keys,
    _require_int,
    _require_mapping,
    _required_field,
    load_yaml_strict,
)
from agent_context.metadata.enums import AUTHORITY_TRUST, Authority
from agent_context.query.parser import PARSER_VERSION

RANKER_CONFIG_FILENAME = "ranker.yaml"
NORMALIZATION = "minmax-neg-bm25.v1"
FEATURES = ("bm25", "coverage", "authority", "current_project", "weak_signal", "recency", "checkbox_progress")
_TOP_KEYS = frozenset(
    {"weights", "bm25_like_only_neutral", "recency_neutral", "recency_half_life_days", "candidate_pool", "manual_deadline_ms"}
)


@dataclass(frozen=True)
class RankerConfig:
    weights: Mapping[str, float]
    bm25_like_only_neutral: float
    recency_neutral: float
    recency_half_life_days: float
    candidate_pool: int
    manual_deadline_ms: int


@dataclass(frozen=True)
class Candidate:
    chunk_pk: int
    source_root_id: str
    relative_path: str
    bm25_raw: float | None
    chunk_text: str
    authority: str
    lifecycle: str
    project_id: str | None
    doc_timestamp: str | None
    rank_signals: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Feature:
    raw: float | str | None
    normalized: float
    weight: float


@dataclass(frozen=True)
class Scored:
    candidate: Candidate
    score: float
    breakdown: Mapping[str, Feature]


def _require_number(value: Any, context: str, *, minimum: float | None = None, maximum: float | None = None, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ConfigError(f"{context}: must be a finite number, got {value!r}")
    if minimum is not None and value < minimum:
        raise ConfigError(f"{context}: must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{context}: must be <= {maximum}, got {value}")
    if positive and value <= 0:
        raise ConfigError(f"{context}: must be > 0, got {value}")
    return float(value)


def load_ranker_config(repo_config_dir: Path) -> RankerConfig:
    path = repo_config_dir / RANKER_CONFIG_FILENAME
    data = _require_mapping(load_yaml_strict(path), str(path))
    ctx = str(path)
    _reject_unknown_keys(data, _TOP_KEYS, ctx)
    raw_weights = _require_mapping(_required_field(data, "weights", f"{ctx}.weights"), f"{ctx}.weights")
    _reject_unknown_keys(raw_weights, frozenset(FEATURES), f"{ctx}.weights")
    weights = {
        name: _require_number(_required_field(raw_weights, name, f"{ctx}.weights.{name}"), f"{ctx}.weights.{name}", minimum=0.0)
        for name in FEATURES
    }
    if weights["checkbox_progress"] != 0:
        raise ConfigError(f"{ctx}.weights.checkbox_progress: must be 0 (recorded for calibration only)")
    # recency is at most 1.0, so capping its weight below one authority level (weight/3)
    # guarantees it can never overturn a one-level authority difference.
    if not weights["recency"] < weights["authority"] / 3:
        raise ConfigError(f"{ctx}.weights.recency: must be < authority/3 so recency cannot outweigh authority")
    return RankerConfig(
        weights=weights,
        bm25_like_only_neutral=_require_number(
            _required_field(data, "bm25_like_only_neutral", f"{ctx}.bm25_like_only_neutral"), f"{ctx}.bm25_like_only_neutral", minimum=0.0, maximum=1.0
        ),
        recency_neutral=_require_number(
            _required_field(data, "recency_neutral", f"{ctx}.recency_neutral"), f"{ctx}.recency_neutral", minimum=0.0, maximum=1.0
        ),
        recency_half_life_days=_require_number(
            _required_field(data, "recency_half_life_days", f"{ctx}.recency_half_life_days"),
            f"{ctx}.recency_half_life_days",
            positive=True,
        ),
        candidate_pool=_require_int(
            _required_field(data, "candidate_pool", f"{ctx}.candidate_pool"), f"{ctx}.candidate_pool", minimum=1
        ),
        manual_deadline_ms=_require_int(
            _required_field(data, "manual_deadline_ms", f"{ctx}.manual_deadline_ms"), f"{ctx}.manual_deadline_ms", minimum=1
        ),
    )


def ranker_version(cfg: RankerConfig) -> str:
    payload = {
        "weights": dict(cfg.weights),
        "bm25_like_only_neutral": cfg.bm25_like_only_neutral,
        "recency_neutral": cfg.recency_neutral,
        "recency_half_life_days": cfg.recency_half_life_days,
        "candidate_pool": cfg.candidate_pool,
        "manual_deadline_ms": cfg.manual_deadline_ms,
        "parser": PARSER_VERSION,
        "normalization": NORMALIZATION,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "r1-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def _authority_trust(value: str) -> int:
    try:
        return AUTHORITY_TRUST[Authority(value)]
    except ValueError:
        return AUTHORITY_TRUST[Authority.UNKNOWN]


def _recency(timestamp: str | None, now: datetime, cfg: RankerConfig) -> float:
    if not timestamp:
        return cfg.recency_neutral
    try:
        parsed = datetime.fromisoformat(timestamp)
    except ValueError:
        return cfg.recency_neutral
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    days = (now - parsed).total_seconds() / 86400
    if days <= 0:
        return 1.0
    return 0.5 ** (days / cfg.recency_half_life_days)


def _score_one(
    cand: Candidate,
    bm25_norm: float,
    *,
    coverage_grams: Sequence[str],
    project_ids: frozenset[str],
    now: datetime,
    cfg: RankerConfig,
) -> Scored:
    w = cfg.weights
    folded = cand.chunk_text.casefold()
    coverage = sum(1 for g in coverage_grams if g in folded) / len(coverage_grams) if coverage_grams else 0.0
    authority = _authority_trust(cand.authority) / 3
    in_project = 1.0 if cand.project_id is not None and cand.project_id in project_ids else 0.0
    weak = 1.0 if cand.lifecycle == "superseded" else 0.5 if cand.lifecycle == "completed" else 0.0
    recency = _recency(cand.doc_timestamp, now, cfg)
    checkbox = dict(cand.rank_signals).get("checkbox_progress")
    breakdown = {
        "bm25": Feature(cand.bm25_raw, bm25_norm, w["bm25"]),
        "coverage": Feature(coverage, coverage, w["coverage"]),
        "authority": Feature(cand.authority, authority, w["authority"]),
        "current_project": Feature(cand.project_id, in_project, w["current_project"]),
        # Penalty: stored weight is negative so normalized * weight is the real contribution (raw may be a string).
        "weak_signal": Feature(cand.lifecycle, weak, -w["weak_signal"]),
        "recency": Feature(cand.doc_timestamp, recency, w["recency"]),
        # Derived signal kept for calibration only; weight is fixed at 0 and never affects score.
        "checkbox_progress": Feature(checkbox, 0.0, 0.0),
    }
    score = sum(f.normalized * f.weight for f in breakdown.values())
    return Scored(cand, score, breakdown)


def score_documents(
    candidates: Sequence[Candidate],
    *,
    coverage_grams: Sequence[str],
    project_ids: frozenset[str],
    now: datetime,
    cfg: RankerConfig,
) -> list[Scored]:
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    raws = [-c.bm25_raw for c in candidates if c.bm25_raw is not None]
    lo, hi = (min(raws), max(raws)) if raws else (0.0, 0.0)
    best: dict[tuple[str, str], Scored] = {}
    for cand in candidates:
        if cand.bm25_raw is None:
            norm = cfg.bm25_like_only_neutral
        elif hi == lo:
            norm = 1.0
        else:
            norm = (-cand.bm25_raw - lo) / (hi - lo)
        scored = _score_one(cand, norm, coverage_grams=coverage_grams, project_ids=project_ids, now=now, cfg=cfg)
        key = (cand.source_root_id, cand.relative_path)
        cur = best.get(key)
        if cur is None or (-scored.score, cand.chunk_pk) < (-cur.score, cur.candidate.chunk_pk):
            best[key] = scored
    return sorted(
        best.values(),
        key=lambda s: (
            -s.score,
            -_authority_trust(s.candidate.authority),
            s.candidate.source_root_id,
            s.candidate.relative_path,
            s.candidate.chunk_pk,
        ),
    )
