"""Policy/scope filtering, content-group representative selection, candidate retrieval and ranking
(spec 7.3, 7.4, 5.3). Read-only: `run_search` only reads through the connection it is given and never
touches the state directory, configuration files or the clock; `search` is the thin online entry.

Order of work (spec 7.3): eligible documents -> one representative per content group (both decided
in SQL, before any candidate truncation) -> FTS/LIKE candidates from representatives only -> ranking.
"""
from __future__ import annotations

import dataclasses
import json
import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from agent_context.config.models import AppConfig
from agent_context.metadata.enums import AUTHORITY_TRUST
from agent_context.query.context import ProjectContext
from agent_context.query.errors import (
    DEADLINE_EXCEEDED, INDEX_UNAVAILABLE, INVALID_ARGUMENTS, NOT_FOUND, NOT_REPRESENTATIVE, QueryError,
)
from agent_context.query.integrity import IngestIntegrity, summarize_ingest_integrity
from agent_context.query.parser import ParsedQuery, parse_query
from agent_context.query.ranker import Candidate, RankerConfig, ranker_version, score_documents
from agent_context.query.snapshot import Freshness, observe_freshness, read_snapshot
from agent_context.runtime.statefiles import Clock, StateLayout

MAX_LIMIT = 20
MAX_GET_CHARS = 50_000
DEFAULT_GET_CHARS = 20_000  # CLI/MCP default; get() itself takes max_chars explicitly
SNIPPET_CONTEXT = 120
SNIPPET_FALLBACK = 240
_PROGRESS_STEPS = 100  # VM instructions between deadline checks

_AUTO_POLICIES = ("auto-body", "auto-hint")
_MANUAL_POLICIES = (*_AUTO_POLICIES, "manual-only")
_AUTHORITY_CASE = "CASE d.authority " + " ".join(
    f"WHEN '{a.value}' THEN {t}" for a, t in AUTHORITY_TRUST.items() if t > 0
) + " ELSE 0 END"


@dataclass(frozen=True)
class SearchFilters:
    source_kinds: frozenset[str] | None = None


@dataclass(frozen=True)
class SearchResult:
    source_root_id: str
    relative_path: str
    source_kind: str
    authority: str
    lifecycle: str
    scope: str
    project_id: str | None
    ownership_status: str | None
    configured_retrieval_policy: str
    effective_retrieval_policy: str
    metadata_basis: object
    policy_adjustments: list[dict[str, Any]]
    derived_signals: list[dict[str, Any]]
    content_group_id: str
    duplicate_count: int
    score: float
    score_breakdown: dict[str, dict[str, Any]]
    snippet: str
    heading_path: list[str]
    start_line: int
    end_line: int
    canonical_path: str  # CLI only; the MCP serializer drops it
    # Hint fields (Plan 4 D8): the MCP serializer's allowlist does not include them.
    title: str | None
    summary: str | None
    content_hash: str
    doc_timestamp: str | None
    doc_timestamp_source: str | None


QueryStatus = Literal["ok", "no_searchable_terms", "truncated", "no_match"]


@dataclass(frozen=True)
class SearchResponse:
    results: list[SearchResult]
    freshness: Freshness
    project_context: ProjectContext
    scope: str
    ranker_version: str
    query: ParsedQuery
    like_truncated: bool
    broader_scope_matches: int | None
    scored_at: str
    query_status: QueryStatus = "ok"
    ingest_integrity: IngestIntegrity | None = None


def _compute_query_status(
    parsed: ParsedQuery, *, results_count: int, like_truncated: bool
) -> QueryStatus:
    if parsed.fts_match is None and not parsed.like_patterns:
        return "truncated" if (parsed.truncated or parsed.fragments_truncated) else "no_searchable_terms"
    if parsed.truncated or parsed.fragments_truncated or like_truncated:
        return "truncated"
    if results_count == 0:
        return "no_match"
    return "ok"


def _eligibility_where(
    *, scope: str, mode: str, source_kinds: frozenset[str] | None, project_ids: frozenset[str]
) -> tuple[list[str], list[Any]]:
    where = ["d.effective_retrieval_policy IN (SELECT value FROM json_each(?))"]
    params: list[Any] = [json.dumps(list(_MANUAL_POLICIES if mode == "manual" else _AUTO_POLICIES))]
    if scope == "default":
        where.append("(d.scope = 'global' OR d.project_id IN (SELECT value FROM json_each(?)))")
        params.append(json.dumps(sorted(project_ids)))
    if source_kinds is not None:
        where.append("d.source_kind IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(sorted(source_kinds)))
    return where, params


def _rep_cte(
    *,
    scope: str,
    mode: str,
    source_kinds: frozenset[str] | None,
    project_ids: frozenset[str],
    canonical_root_ids: frozenset[str],
    content_group_id: str | None = None,
) -> tuple[str, list[Any]]:
    """`rep` rows with rn = 1 are the eligible representatives; duplicate_count counts eligible copies."""
    where, elig_params = _eligibility_where(
        scope=scope, mode=mode, source_kinds=source_kinds, project_ids=project_ids
    )
    params: list[Any] = [json.dumps(sorted(canonical_root_ids)), *elig_params]
    if content_group_id is not None:
        where.append("d.content_group_id = ?")
        params.append(content_group_id)
    # is_main_checkout below re-encodes the repo source_root_id format (kind ':repo:' identity). Its owner is
    # adapters/discovery.py repo_source_root_id(); the query package may not import it, so keep them in sync
    # (tests/query/test_search.py::test_main_checkout_copy_wins_the_representative_tie fails if they drift).
    sql = f"""WITH eligible AS (
  SELECT d.source_root_id, d.relative_path, d.canonical_path, d.source_kind, d.content_group_id, d.project_id,
         d.ownership_status, d.authority, d.lifecycle, d.scope, d.configured_retrieval_policy,
         d.effective_retrieval_policy, d.metadata_basis, d.doc_timestamp,
         d.doc_timestamp_source, d.title, d.summary, d.content_hash,
         (d.source_root_id IN (SELECT value FROM json_each(?))) AS is_canonical,
         EXISTS (SELECT 1 FROM repos r WHERE r.status = 'ok'
                 AND d.source_root_id = d.source_kind || ':repo:' || r.repo_identity) AS is_main_checkout,
         {_AUTHORITY_CASE} AS authority_trust
  FROM documents d
  WHERE {' AND '.join(where)}
), rep AS (
  SELECT e.*,
         ROW_NUMBER() OVER (PARTITION BY e.content_group_id
           ORDER BY e.is_canonical DESC, e.is_main_checkout DESC, e.authority_trust DESC,
                    e.source_root_id, e.relative_path) AS rn,
         COUNT(*) OVER (PARTITION BY e.content_group_id) AS duplicate_count
  FROM eligible e
)"""
    return sql, params


_CANDIDATE_COLUMNS = """c.chunk_pk, c.source_root_id, c.relative_path, c.heading_path, c.text, c.start_line, c.end_line,
       r.canonical_path, r.source_kind, r.content_group_id, r.project_id, r.ownership_status, r.authority, r.lifecycle,
       r.scope, r.configured_retrieval_policy, r.effective_retrieval_policy, r.metadata_basis, r.doc_timestamp,
       r.doc_timestamp_source, r.title, r.summary, r.content_hash, r.duplicate_count"""
_REP_JOIN = "JOIN rep r ON r.source_root_id = c.source_root_id AND r.relative_path = c.relative_path AND r.rn = 1"


class _Deadline:
    """One end time per run_search, shared by every phase that can run long (spec 7.5 "同一個 deadline").
    Entering installs the abort handler for one statement phase; leaving always uninstalls it."""

    def __init__(self, conn: sqlite3.Connection, budget_ms: int, deadline_at: float | None = None) -> None:
        self._conn = conn
        self._deadline_at = deadline_at
        end = time.monotonic() + budget_ms / 1000
        self._end = end if deadline_at is None else min(end, deadline_at)  # the earlier end time wins

    def absolute_expired(self) -> bool:
        """True once the caller's absolute deadline (not merely the relative budget) has passed."""
        return self._deadline_at is not None and time.monotonic() >= self._deadline_at

    def expired(self) -> bool:
        return time.monotonic() >= self._end

    def interrupted(self, exc: sqlite3.OperationalError) -> bool:
        """True only for our own abort; any other OperationalError is a real failure."""
        return self.expired() and "interrupt" in str(exc).lower()

    def __enter__(self) -> _Deadline:
        self._conn.set_progress_handler(lambda: 1 if self.expired() else 0, _PROGRESS_STEPS)
        return self

    def __exit__(self, *exc: object) -> None:
        self._conn.set_progress_handler(None, 0)


def _fetch(conn: sqlite3.Connection, sql: str, params: list[Any]) -> list[dict[str, Any]]:
    cursor = conn.execute(sql, params)
    names = [c[0] for c in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def _like_clause(patterns: tuple[str, ...]) -> str:
    return " OR ".join("c.text LIKE ? ESCAPE '\\'" for _ in patterns)


def _snippet(text: str, parsed: ParsedQuery) -> str:
    for fragment in parsed.fragments:
        if fragment.route == "skipped":
            continue
        found = re.search(re.escape(fragment.text), text, re.IGNORECASE)
        if found:
            return text[max(0, found.start() - SNIPPET_CONTEXT) : found.end() + SNIPPET_CONTEXT]
    return text[:SNIPPET_FALLBACK]


def _decode(raw: str | None) -> Any:
    return None if raw is None else json.loads(raw)


def _broader_scope_matches(
    conn: sqlite3.Connection, parsed: ParsedQuery, *, mode: str, filters: SearchFilters,
    canonical_root_ids: frozenset[str], deadline: _Deadline,
) -> int | None:
    if deadline.expired():
        return None
    cte, params = _rep_cte(
        scope="all", mode=mode, source_kinds=filters.source_kinds, project_ids=frozenset(), canonical_root_ids=canonical_root_ids
    )
    hits: list[str] = []
    if parsed.fts_match is not None:
        hits.append("c.chunk_pk IN (SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?)")
        params.append(parsed.fts_match)
    if parsed.like_patterns:
        hits.append(_like_clause(parsed.like_patterns))
        params.extend(parsed.like_patterns)
    # Representatives are one per content group, so counting them counts groups (not matching chunks).
    sql = f"""{cte}
SELECT COUNT(*) FROM rep r WHERE r.rn = 1 AND EXISTS (
  SELECT 1 FROM chunks c WHERE c.source_root_id = r.source_root_id AND c.relative_path = r.relative_path
    AND ({' OR '.join(hits)}))"""
    try:
        with deadline:
            return int(conn.execute(sql, params).fetchone()[0])
    except sqlite3.OperationalError as exc:
        if not deadline.interrupted(exc):
            raise
        return None


def _build_result(
    conn: sqlite3.Connection, r: dict[str, Any], *, score: float, score_breakdown: dict[str, dict[str, Any]],
    snippet: str, heading_path: list[str], start_line: int, end_line: int,
) -> SearchResult:
    """One SearchResult from a representative row (`rep` columns) plus its stored provenance."""
    key = (r["source_root_id"], r["relative_path"])
    adjustments = [
        {"rule_id": rule, "reason": reason, "evidence": _decode(ev), "before": before, "after": after}
        for rule, reason, ev, before, after in conn.execute(
            "SELECT rule_id, reason, evidence, before, after FROM policy_adjustments "
            "WHERE source_root_id = ? AND relative_path = ? ORDER BY rule_id",
            key,
        )
    ]
    signals = [
        {"signal": sig, "value": val, "rule_version": ver, "evidence": _decode(ev), "effect": eff}
        for sig, val, ver, ev, eff in conn.execute(
            "SELECT signal, value, rule_version, evidence, effect FROM derived_signals "
            "WHERE source_root_id = ? AND relative_path = ? ORDER BY signal, rule_version",
            key,
        )
    ]
    return SearchResult(
        source_root_id=key[0], relative_path=key[1], source_kind=r["source_kind"], authority=r["authority"],
        lifecycle=r["lifecycle"], scope=r["scope"], project_id=r["project_id"],
        ownership_status=r["ownership_status"],
        configured_retrieval_policy=r["configured_retrieval_policy"],
        effective_retrieval_policy=r["effective_retrieval_policy"],
        metadata_basis=_decode(r["metadata_basis"]), policy_adjustments=adjustments, derived_signals=signals,
        content_group_id=r["content_group_id"], duplicate_count=r["duplicate_count"], score=score,
        score_breakdown=score_breakdown, snippet=snippet, heading_path=heading_path,
        start_line=start_line, end_line=end_line, canonical_path=r["canonical_path"],
        title=r["title"], summary=r["summary"], content_hash=r["content_hash"],
        doc_timestamp=r["doc_timestamp"], doc_timestamp_source=r["doc_timestamp_source"],
    )


def _validate_scope_mode(scope: object, mode: object) -> None:
    """Both values select access rules; anything else must fail instead of silently widening or loosening them."""
    if scope not in ("default", "all"):
        raise QueryError(INVALID_ARGUMENTS, "scope must be 'default' or 'all'")
    if mode not in ("auto", "manual"):
        raise QueryError(INVALID_ARGUMENTS, "mode must be 'auto' or 'manual'")


def run_search(
    conn: sqlite3.Connection,
    *,
    query: str,
    project_context: ProjectContext,
    scope: Literal["default", "all"],
    filters: SearchFilters,
    limit: int,
    mode: Literal["auto", "manual"],
    freshness: Freshness,
    canonical_root_ids: frozenset[str],
    ranker: RankerConfig,
    now: datetime,
    deadline_at: float | None = None,
) -> SearchResponse:
    _validate_scope_mode(scope, mode)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise QueryError(INVALID_ARGUMENTS, f"limit must be between 1 and {MAX_LIMIT}")
    if deadline_at is not None and time.monotonic() >= deadline_at:
        raise QueryError(DEADLINE_EXCEEDED, "query deadline exceeded")
    parsed = parse_query(query, mode)
    if (parsed.fts_match is None and not parsed.like_patterns) or (mode == "auto" and freshness.stale):
        return SearchResponse(
            [], freshness, project_context, scope, ranker_version(ranker), parsed, False, None, now.isoformat(),
            query_status=_compute_query_status(parsed, results_count=0, like_truncated=False),
        )

    deadline = _Deadline(conn, ranker.manual_deadline_ms, deadline_at)
    cte, cte_params = _rep_cte(
        scope=scope, mode=mode, source_kinds=filters.source_kinds,
        project_ids=project_context.project_ids, canonical_root_ids=canonical_root_ids,
    )
    pool = ranker.candidate_pool
    rows: dict[int, dict[str, Any]] = {}
    if parsed.fts_match is not None:
        fts_sql = f"""{cte}
SELECT {_CANDIDATE_COLUMNS}, bm25(chunks_fts) AS bm25_raw
FROM chunks_fts JOIN chunks c ON c.chunk_pk = chunks_fts.rowid {_REP_JOIN}
WHERE chunks_fts MATCH ?
ORDER BY bm25(chunks_fts), c.chunk_pk LIMIT ?"""
        if deadline_at is None:
            fts_rows = _fetch(conn, fts_sql, [*cte_params, parsed.fts_match, pool])
        else:
            try:
                with deadline:
                    fts_rows = _fetch(conn, fts_sql, [*cte_params, parsed.fts_match, pool])
            except sqlite3.OperationalError as exc:
                if not deadline.interrupted(exc):
                    raise
                raise QueryError(DEADLINE_EXCEEDED, "query deadline exceeded") from exc
        for row in fts_rows:
            rows[row["chunk_pk"]] = row

    like_truncated = False
    if parsed.like_patterns:
        like_sql = f"""{cte}
SELECT {_CANDIDATE_COLUMNS}, NULL AS bm25_raw
FROM chunks c {_REP_JOIN}
WHERE c.text LIKE ? ESCAPE '\\'
ORDER BY c.chunk_pk LIMIT ?"""
        like_rows: dict[int, dict[str, Any]] = {}
        with deadline:
            try:
                for pattern in parsed.like_patterns:
                    if deadline.expired() or len(like_rows) >= pool:
                        like_truncated = like_truncated or deadline.expired()
                        break
                    for row in _fetch(conn, like_sql, [*cte_params, pattern, pool - len(like_rows)]):
                        like_rows.setdefault(row["chunk_pk"], row)
            except sqlite3.OperationalError as exc:
                if not deadline.interrupted(exc):
                    raise
                like_truncated = True
        if deadline.absolute_expired():
            raise QueryError(DEADLINE_EXCEEDED, "query deadline exceeded")
        for pk, row in like_rows.items():
            rows.setdefault(pk, row)  # an FTS hit for the same chunk keeps its bm25_raw

    doc_keys = sorted({(r["source_root_id"], r["relative_path"]) for r in rows.values()})
    rank_signals: dict[tuple[str, str], list[tuple[str, str]]] = {}
    if doc_keys:
        keys_json = json.dumps([[k[0], k[1]] for k in doc_keys])
        for root, rel, signal, value in conn.execute(
            "SELECT source_root_id, relative_path, signal, value FROM derived_signals "
            "WHERE effect = 'rank' AND EXISTS (SELECT 1 FROM json_each(?) k "
            "WHERE json_extract(k.value, '$[0]') = source_root_id AND json_extract(k.value, '$[1]') = relative_path) "
            "ORDER BY signal, rule_version",
            (keys_json,),
        ):
            rank_signals.setdefault((root, rel), []).append((signal, value))

    candidates = [
        Candidate(
            chunk_pk=pk, source_root_id=r["source_root_id"], relative_path=r["relative_path"], bm25_raw=r["bm25_raw"],
            chunk_text=r["text"], authority=r["authority"], lifecycle=r["lifecycle"], project_id=r["project_id"],
            doc_timestamp=r["doc_timestamp"], rank_signals=tuple(rank_signals.get((r["source_root_id"], r["relative_path"]), ())),
        )
        for pk, r in sorted(rows.items())
    ]
    scored = score_documents(
        candidates, coverage_grams=parsed.coverage_grams, project_ids=project_context.project_ids, now=now, cfg=ranker
    )[:limit]

    results = []
    for s in scored:
        r = rows[s.candidate.chunk_pk]
        results.append(
            _build_result(
                conn, r, score=s.score,
                score_breakdown={
                    name: {"raw": f.raw, "normalized": f.normalized, "weight": f.weight} for name, f in s.breakdown.items()
                },
                snippet=_snippet(r["text"], parsed), heading_path=_decode(r["heading_path"]),
                start_line=r["start_line"], end_line=r["end_line"],
            )
        )

    broader = None
    if scope == "default" and not results:
        broader = _broader_scope_matches(
            conn, parsed, mode=mode, filters=filters, canonical_root_ids=canonical_root_ids, deadline=deadline
        )
    return SearchResponse(
        results, freshness, project_context, scope, ranker_version(ranker), parsed, like_truncated, broader, now.isoformat(),
        query_status=_compute_query_status(parsed, results_count=len(results), like_truncated=like_truncated),
    )


def search(
    query: str,
    project_context: ProjectContext,
    scope: Literal["default", "all"],
    filters: SearchFilters,
    limit: int,
    mode: Literal["auto", "manual"],
    *,
    config: AppConfig,
    layout: StateLayout,
    ranker: RankerConfig,
    clock: Clock,
    deadline_at: float | None = None,
) -> SearchResponse:
    with read_snapshot(config.local.db_path) as (conn, meta):
        freshness = observe_freshness(config, layout, meta, clock=clock)
        if freshness.observed_state == "unavailable":
            raise QueryError(INDEX_UNAVAILABLE, f"index unavailable: {freshness.reason or 'unavailable'}")
        resp = run_search(
            conn, query=query, project_context=project_context, scope=scope, filters=filters, limit=limit, mode=mode,
            freshness=freshness, canonical_root_ids=frozenset(r.source_root_id for r in config.local.roots if r.canonical),
            ranker=ranker, now=clock.now(),
            deadline_at=deadline_at,
        )
        integrity = summarize_ingest_integrity(
            conn,
            config=config,
            project_context=project_context,
            scope=scope,
            mode=mode,
            source_kinds=filters.source_kinds,
        )
        return dataclasses.replace(resp, ingest_integrity=integrity)


@dataclass(frozen=True)
class Segment:
    ordinal: int
    start_line: int
    end_line: int
    heading_path: list[str]
    text: str


@dataclass(frozen=True)
class GetResponse:
    document: SearchResult  # score 0.0, score_breakdown {}, snippet ""; heading_path [] and lines = covered range (0, 0 if none)
    segments: list[Segment]
    requested_range: tuple[int, int] | None
    covered_range: tuple[int, int] | None
    truncated: bool
    freshness: Freshness
    project_context: ProjectContext
    scope: str


def document_segments(conn: sqlite3.Connection, source_root_id: str, relative_path: str) -> list[Segment]:
    """Indexed chunks of one document in ordinal order, as stored (no joining, no gap filling)."""
    return [
        Segment(ordinal, start, end, _decode(heading), text)
        for ordinal, start, end, heading, text in conn.execute(
            "SELECT ordinal, start_line, end_line, heading_path, text FROM chunks "
            "WHERE source_root_id = ? AND relative_path = ? ORDER BY ordinal",
            (source_root_id, relative_path),
        )
    ]


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def run_get(
    conn: sqlite3.Connection,
    source_root_id: str,
    relative_path: str,
    line_range: tuple[int, int] | None,
    max_chars: int,
    *,
    project_context: ProjectContext,
    scope: Literal["default", "all"],
    mode: Literal["auto", "manual"],
    freshness: Freshness,
    canonical_root_ids: frozenset[str],
) -> GetResponse:
    _validate_scope_mode(scope, mode)
    if not _is_int(max_chars) or not 1 <= max_chars <= MAX_GET_CHARS:
        raise QueryError(INVALID_ARGUMENTS, f"max_chars must be between 1 and {MAX_GET_CHARS}")
    if line_range is not None:
        if (
            not isinstance(line_range, (tuple, list)) or len(line_range) != 2
            or not all(_is_int(n) for n in line_range) or not 1 <= line_range[0] <= line_range[1]
        ):
            raise QueryError(INVALID_ARGUMENTS, "line_range must be two integers with 1 <= start <= end")
        line_range = (line_range[0], line_range[1])
    elig_where, elig_params = _eligibility_where(
        scope=scope, mode=mode, source_kinds=None, project_ids=project_context.project_ids
    )
    # Primary-key visibility check first: hidden and missing documents fail identically with NOT_FOUND
    # before ranking any sibling copies in the content group.
    target_rows = _fetch(
        conn,
        f"SELECT d.content_group_id FROM documents d "
        f"WHERE d.source_root_id = ? AND d.relative_path = ? AND {' AND '.join(elig_where)}",
        [source_root_id, relative_path, *elig_params],
    )
    if not target_rows:
        raise QueryError(NOT_FOUND, "document not found")
    target_group_id = target_rows[0]["content_group_id"]

    cte, params = _rep_cte(
        scope=scope,
        mode=mode,
        source_kinds=None,
        project_ids=project_context.project_ids,
        canonical_root_ids=canonical_root_ids,
        content_group_id=target_group_id,
    )
    group_rows = _fetch(conn, f"{cte} SELECT * FROM rep WHERE rn = 1", params)
    if not group_rows:
        raise QueryError(NOT_FOUND, "document not found")
    row = group_rows[0]
    if (row["source_root_id"], row["relative_path"]) != (source_root_id, relative_path):
        raise QueryError(
            NOT_REPRESENTATIVE,
            f"document is not the representative of its content group; use {row['source_root_id']}:{row['relative_path']}",
        )

    # Spec 7.5: only manual queries may read a stale snapshot; auto mode keeps the access checks above
    # but returns no content, like run_search.
    segments = [] if mode == "auto" and freshness.stale else document_segments(conn, source_root_id, relative_path)
    if line_range is not None:
        a, b = line_range
        segments = [g for g in segments if g.start_line <= b and g.end_line >= a]
    out: list[Segment] = []
    remaining = max_chars
    truncated = False
    for seg in segments:
        if len(seg.text) <= remaining:
            out.append(seg)
            remaining -= len(seg.text)
            continue
        if remaining > 0:
            prefix = seg.text[:remaining]
            newline_span = prefix.count("\n") - 1 if prefix.endswith("\n") else prefix.count("\n")
            new_end_line = min(seg.end_line, max(seg.start_line, seg.start_line + newline_span))
            out.append(dataclasses.replace(seg, text=prefix, end_line=new_end_line))
        truncated = True
        break
    covered = (min(g.start_line for g in out), max(g.end_line for g in out)) if out else None
    document = _build_result(
        conn, row, score=0.0, score_breakdown={}, snippet="", heading_path=[],
        start_line=covered[0] if covered else 0, end_line=covered[1] if covered else 0,
    )
    return GetResponse(document, out, line_range, covered, truncated, freshness, project_context, scope)


def get(
    source_root_id: str,
    relative_path: str,
    line_range: tuple[int, int] | None,
    max_chars: int,
    project_context: ProjectContext,
    scope: Literal["default", "all"],
    mode: Literal["auto", "manual"],
    *,
    config: AppConfig,
    layout: StateLayout,
    clock: Clock,
) -> GetResponse:
    with read_snapshot(config.local.db_path) as (conn, meta):
        freshness = observe_freshness(config, layout, meta, clock=clock)
        if freshness.observed_state == "unavailable":
            raise QueryError(INDEX_UNAVAILABLE, f"index unavailable: {freshness.reason or 'unavailable'}")
        return run_get(
            conn, source_root_id, relative_path, line_range, max_chars, project_context=project_context, scope=scope,
            mode=mode, freshness=freshness, canonical_root_ids=frozenset(r.source_root_id for r in config.local.roots if r.canonical),
        )
