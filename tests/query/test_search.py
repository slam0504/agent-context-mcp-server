"""Plan 3 Task 5: run_search / search. Uses the real writer-built `indexed_project` (see its
docstring for the document table) and, for pool-size tests, a small dedicated index."""
from __future__ import annotations

import dataclasses
import json
import os
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from agent_context.config.loader import load_config
from agent_context.query import engine
from agent_context.query.context import ProjectContext
from agent_context.query.engine import SearchFilters, SearchResponse, run_search, search
from agent_context.query.errors import INDEX_UNAVAILABLE, INVALID_ARGUMENTS, QueryError
from agent_context.query.ranker import FEATURES, RankerConfig, load_ranker_config
from agent_context.query.snapshot import observe_freshness, read_snapshot
from agent_context.runtime import pending
from agent_context.runtime.statefiles import StateLayout
from agent_context.store import schema, sync

# tests/query/conftest.py is not importable (no test package); these mirror its constants.
T0 = datetime(2026, 10, 8, 0, 0, 0, tzinfo=timezone.utc)
SHIPPED_CONFIG = Path(__file__).resolve().parent.parent.parent / "config"


def _doc(name: str, body: str, status: str | None = None) -> str:
    status_line = f"status: {status}\n" if status else ""
    return f"---\nname: {name}\n{status_line}---\n{body}"

RANKER = load_ranker_config(SHIPPED_CONFIG)
NO_FILTERS = SearchFilters()


class Searcher:
    """One read snapshot plus a run() shortcut over the fixture."""

    def __init__(self, project, conn, meta, clock, canonical):
        self.project, self.conn, self.clock, self.canonical = project, conn, clock, canonical
        self.freshness = observe_freshness(project.config, project.layout, meta, clock=clock)

    def run(self, query, *, ctx=ProjectContext.NONE, scope="default", mode="auto", limit=10, filters=NO_FILTERS,
            ranker=RANKER, freshness=None) -> SearchResponse:
        return run_search(
            self.conn, query=query, project_context=ctx, scope=scope, filters=filters, limit=limit, mode=mode,
            freshness=freshness or self.freshness, canonical_root_ids=self.canonical, ranker=ranker, now=T0,
        )

    def alpha(self):
        return ProjectContext("project", frozenset({self.project.project_ids["alpha"]}), True)


@pytest.fixture
def s(indexed_project, clock):
    canonical = frozenset(r.source_root_id for r in indexed_project.config.local.roots if r.canonical)
    with read_snapshot(indexed_project.db_path) as (conn, meta):
        yield Searcher(indexed_project, conn, meta, clock, canonical)


def keys(resp):
    return [(r.source_root_id, r.relative_path) for r in resp.results]


def test_excluded_never_returned_even_with_scope_all(s):
    resp = s.run("Leaked", scope="all", mode="manual")
    assert resp.results == []
    assert ("approved-memory", "excluded-note.md") not in keys(s.run("scratch", scope="all", mode="manual"))


def test_auto_mode_ignores_manual_only_but_manual_returns_it(s):
    assert s.run("proposal").results == []
    assert keys(s.run("proposal", mode="manual")) == [("review-memory", "manual-only.md")]


def test_default_scope_is_project_plus_global(s):
    resp = s.run("blue green", ctx=s.alpha())
    paths = {r.relative_path.rsplit("/", 1)[-1] for r in resp.results}
    assert paths == {"alpha-hint.md"}
    assert {r.project_id for r in resp.results} == {s.project.project_ids["alpha"]}
    glob = s.run("small reviewable commits", ctx=s.alpha())
    assert keys(glob) == [("approved-memory", "global-style.md")]


def test_none_context_returns_global_only(s):
    assert s.run("blue green").results == []
    assert keys(s.run("small reviewable commits")) == [("approved-memory", "global-style.md")]


def test_scope_all_returns_other_projects(s):
    resp = s.run("blue green", scope="all")
    assert {r.relative_path.rsplit("/", 1)[-1] for r in resp.results} == {"alpha-hint.md", "beta-hint.md"}
    assert {r.project_id for r in resp.results} == set(s.project.project_ids.values())


def test_two_char_cjk_matches_only_in_manual(s):
    auto = s.run("資料")
    assert auto.results == [] and auto.query.fts_match is None
    manual = s.run("資料", mode="manual")
    assert keys(manual) == [("approved-memory", "sync-cjk.md")]
    assert manual.results[0].score_breakdown["bm25"]["raw"] is None


def test_all_fragments_skipped_returns_empty_without_match(s):
    statements: list[str] = []
    s.conn.set_trace_callback(statements.append)
    try:
        resp = s.run("Go CI", mode="manual")
    finally:
        s.conn.set_trace_callback(None)
    assert resp.results == [] and resp.query.fts_match is None and resp.query.like_patterns == ()
    assert resp.freshness is s.freshness
    assert not any("MATCH" in stmt for stmt in statements) and statements == []


def test_identical_content_returns_canonical_root_copy_with_duplicate_count(s):
    # a-auto-plain sorts first and ties on everything but is_canonical: only z-auto-canon may win.
    resp = s.run("separating", ctx=s.alpha())
    assert len(resp.results) == 1
    assert resp.results[0].source_root_id == "z-auto-canon" and resp.results[0].duplicate_count == 2
    # approved pair: in manual both are eligible and the canonical approved copy wins ...
    manual = s.run("checklist", mode="manual")
    assert [(r.source_root_id, r.duplicate_count) for r in manual.results] == [("approved-memory", 2)]
    # ... in auto the manual-only mirror is not eligible, so it is not counted either.
    auto = s.run("checklist")
    assert [(r.source_root_id, r.duplicate_count) for r in auto.results] == [("approved-memory", 1)]


def test_duplicate_outside_scope_is_not_counted(s):
    default = s.run("retry", ctx=s.alpha())
    assert len(default.results) == 1 and default.results[0].duplicate_count == 1
    assert default.results[0].project_id == s.project.project_ids["alpha"]
    wide = s.run("retry", ctx=s.alpha(), scope="all")
    assert len(wide.results) == 1 and wide.results[0].duplicate_count == 2


def _build_index(tmp_path: Path, roots: dict[str, tuple[bool, dict[str, str]]]):
    """approved_memory roots only: {root_id: (canonical, {file name: body})}; returns (config, db_path)."""
    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    shutil.copy(SHIPPED_CONFIG / "source-policies.yaml", config_dir / "source-policies.yaml")
    (config_dir / "metadata-overrides.yaml").write_text(
        yaml.safe_dump({"documents": {}, "project_aliases": {"claude_project_slug": {}}}), encoding="utf-8"
    )
    state = tmp_path / "state"
    local_roots = []
    for root_id, (canonical, files) in roots.items():
        d = tmp_path / "src" / root_id
        d.mkdir(parents=True)
        for name, body in files.items():
            status = None
            if isinstance(body, tuple):
                body, status = body
            (d / name).write_text(_doc(Path(name).stem, body, status), encoding="utf-8")
        local_roots.append(
            {"source_root_id": root_id, "kind": "approved_memory", "path": str(d), "canonical": canonical, "required": True}
        )
    local = {
        "roots": local_roots, "scan_roots": [], "discovered_sources": [], "wake": {},
        "state_dir": str(state), "db_path": str(state / "index.db"),
    }
    local_path = tmp_path / "sources.local.yaml"
    local_path.write_text(yaml.safe_dump(local), encoding="utf-8")
    config = load_config(config_dir, local_path)
    StateLayout(state).ensure_dirs()
    assert sync.rebuild(config).outcome == "succeeded"
    return config, config.local.db_path


def _small_run(config, db_path, query, ranker, clock, mode="manual"):
    canonical = frozenset(r.source_root_id for r in config.local.roots if r.canonical)
    with read_snapshot(db_path) as (conn, meta):
        fresh = observe_freshness(config, StateLayout(config.local.state_dir), meta, clock=clock)
        return run_search(
            conn, query=query, project_context=ProjectContext.NONE, scope="default", filters=NO_FILTERS, limit=10,
            mode=mode, freshness=fresh, canonical_root_ids=canonical, ranker=ranker, now=T0,
        )


def test_copies_beyond_candidate_pool_do_not_hide_the_group(tmp_path, clock):
    body = "Pooled rollout checklist shared by many roots.\n"
    roots = {f"a{i}-copy": (False, {"same.md": body}) for i in range(8)}
    roots["zz-canonical"] = (True, {"same.md": body})
    config, db = _build_index(tmp_path, roots)
    ranker = dataclasses.replace(RANKER, candidate_pool=5)
    resp = _small_run(config, db, "Pooled", ranker, clock)
    assert [(r.source_root_id, r.duplicate_count) for r in resp.results] == [("zz-canonical", 9)]


def test_candidate_truncation_is_stable(tmp_path, clock):
    files = {f"doc{n:02d}.md": f"Zebracorn marker line number {n:02d} here.\n" for n in range(10)}
    config, db = _build_index(tmp_path, {"only": (True, files)})
    ranker = dataclasses.replace(RANKER, candidate_pool=3)
    first = _small_run(config, db, "Zebracorn", ranker, clock)
    second = _small_run(config, db, "Zebracorn", ranker, clock)
    assert keys(first) == keys(second) and len(first.results) == 3
    conn = sqlite3.connect(db)
    lowest = {
        (r[0], r[1]) for r in conn.execute("SELECT source_root_id, relative_path FROM chunks ORDER BY chunk_pk LIMIT 3")
    }
    conn.close()
    assert set(keys(first)) == lowest


def test_current_ranks_above_superseded(tmp_path, clock):
    # Equal-length bodies give equal bm25 (the ranker min-max normalizes bm25 inside the pool, so
    # unequal lengths would let a tiny bm25 gap swamp the weak_signal penalty): only lifecycle differs.
    files = {
        "a-old.md": ("Rollout procedure alpha.\n", "superseded"),
        "b-new.md": ("Rollout procedure bravo.\n", "active"),
    }
    config, db = _build_index(tmp_path, {"only": (True, files)})
    resp = _small_run(config, db, "procedure", RANKER, clock)
    assert [r.relative_path for r in resp.results] == ["b-new.md", "a-old.md"]
    assert resp.results[0].score > resp.results[1].score
    assert resp.results[1].score_breakdown["weak_signal"]["normalized"] == 1.0
    assert resp.results[0].score_breakdown["bm25"]["raw"] == resp.results[1].score_breakdown["bm25"]["raw"]


def test_fts_and_like_union_keeps_fts_bm25(s):
    s.project.add_global_doc("like-only.md", "資料庫備份流程每週一次。\n")
    with read_snapshot(s.project.db_path) as (conn, meta):
        t = Searcher(s.project, conn, meta, s.clock, s.canonical)
        resp = t.run("資料同步 資料", mode="manual")
    by = {r.relative_path: r for r in resp.results}
    assert by["sync-cjk.md"].score_breakdown["bm25"]["raw"] is not None  # hit by both FTS and LIKE
    assert by["like-only.md"].score_breakdown["bm25"]["raw"] is None
    assert by["like-only.md"].score_breakdown["bm25"]["normalized"] == RANKER.bm25_like_only_neutral


def test_like_deadline_truncates_but_keeps_fts_results(s):
    spent = dataclasses.replace(RANKER, manual_deadline_ms=0)
    resp = s.run("資料同步 資料", mode="manual", ranker=spent)
    assert resp.like_truncated is True
    assert keys(resp) == [("approved-memory", "sync-cjk.md")]
    # the handler is gone: a normal LIKE-only query on the same connection runs to completion
    again = s.run("資料", mode="manual")
    assert again.like_truncated is False and keys(again) == [("approved-memory", "sync-cjk.md")]


def test_interrupted_like_statement_leaves_connection_usable(s, monkeypatch):
    calls = {"n": 0}

    def expired(self):
        calls["n"] += 1
        return calls["n"] > 1  # the pre-check passes, the progress handler then aborts the statement

    monkeypatch.setattr(engine._Deadline, "expired", expired)
    resp = s.run("資料", mode="manual")
    assert resp.like_truncated is True and resp.results == [] and resp.broader_scope_matches is None
    monkeypatch.undo()
    assert s.conn.in_transaction
    assert s.conn.execute("SELECT 1").fetchone() == (1,)
    assert keys(s.run("資料", mode="manual")) == [("approved-memory", "sync-cjk.md")]


def test_exhausted_like_budget_leaves_no_time_for_broader_scope(s):
    statements: list[str] = []
    s.conn.set_trace_callback(statements.append)
    try:
        resp = s.run("資料", mode="manual", ranker=dataclasses.replace(RANKER, manual_deadline_ms=0))
    finally:
        s.conn.set_trace_callback(None)
    assert resp.like_truncated is True and resp.results == [] and resp.broader_scope_matches is None
    assert not any("COUNT(*)" in stmt for stmt in statements)  # skipped, not run with a fresh budget


def test_non_deadline_sqlite_error_is_not_swallowed(s, monkeypatch):
    monkeypatch.setattr(engine, "_AUTHORITY_CASE", "BOGUS(")
    with pytest.raises(sqlite3.OperationalError):
        s.run("資料", mode="manual")
    assert s.conn.execute("SELECT 1").fetchone() == (1,)


def test_auto_mode_on_stale_index_returns_nothing(s):
    stale = dataclasses.replace(s.freshness, observed_state="requested", stale=True)
    resp = s.run("small reviewable commits", freshness=stale)
    assert resp.results == [] and resp.freshness.stale is True


def test_manual_mode_on_stale_index_returns_results_marked_stale(indexed_project, clock):
    path = indexed_project.approved_dir / "global-style.md"
    pending.write_marker(indexed_project.layout, pending.new_marker(path.resolve(), reason="test", tool=None, clock=clock))
    kwargs = dict(config=indexed_project.config, layout=indexed_project.layout, ranker=RANKER, clock=clock)
    manual = search("small reviewable commits", ProjectContext.NONE, "default", NO_FILTERS, 10, "manual", **kwargs)
    assert keys(manual) == [("approved-memory", "global-style.md")]
    assert manual.freshness.stale is True and manual.freshness.observed_state == "requested"
    auto = search("small reviewable commits", ProjectContext.NONE, "default", NO_FILTERS, 10, "auto", **kwargs)
    assert auto.results == []


def test_broader_scope_matches_counts_only_matching_hidden_groups(s):
    resp = s.run("beta", ctx=s.alpha())
    assert resp.results == [] and resp.broader_scope_matches == 1


def test_broader_scope_matches_is_zero_for_a_string_matching_nothing(s):
    resp = s.run("qqqzzzxxxwww", ctx=s.alpha())
    assert resp.results == [] and resp.broader_scope_matches == 0


def test_broader_scope_matches_is_none_when_results_exist(s):
    assert s.run("small reviewable commits", ctx=s.alpha()).broader_scope_matches is None
    assert s.run("beta", ctx=s.alpha(), scope="all").broader_scope_matches is None


@pytest.mark.parametrize("limit", [0, 21, -1])
def test_limit_over_20_is_invalid_arguments(s, limit):
    with pytest.raises(QueryError) as info:
        s.run("small reviewable commits", limit=limit)
    assert info.value.code == INVALID_ARGUMENTS
    assert len(s.run("small reviewable commits", limit=20).results) == 1


def test_same_query_twice_gives_identical_order(s):
    first = s.run("blue green", scope="all", mode="manual")
    second = s.run("blue green", scope="all", mode="manual")
    assert keys(first) == keys(second) and [r.score for r in first.results] == [r.score for r in second.results]
    assert len(first.results) >= 2


def test_run_search_reads_no_state_dir_or_config(indexed_project, clock, dir_snapshot):
    canonical = frozenset(r.source_root_id for r in indexed_project.config.local.roots if r.canonical)
    conn = schema.open_reader(indexed_project.db_path)
    try:
        conn.execute("BEGIN")
        meta = schema.read_meta(conn)
        fresh = observe_freshness(indexed_project.config, indexed_project.layout, meta, clock=clock)
        # prime the reader (shared-memory mapping), then take away everything but the database itself
        conn.execute("SELECT count(*) FROM chunks").fetchone()
        shutil.rmtree(indexed_project.config_dir)
        indexed_project.local_config.unlink()
        state = indexed_project.layout.root
        before = dir_snapshot(state)
        resp = run_search(
            conn, query="small reviewable commits", project_context=ProjectContext.NONE, scope="default",
            filters=NO_FILTERS, limit=10, mode="manual", freshness=fresh, canonical_root_ids=canonical,
            ranker=RANKER, now=T0,
        )
        after = dir_snapshot(state)
    finally:
        conn.close()
    assert keys(resp) == [("approved-memory", "global-style.md")]
    assert before == after


def test_every_result_carries_provenance_and_breakdown(s):
    resp = s.run("deployment procedure", mode="manual")
    assert len(resp.results) == 2
    old = next(r for r in resp.results if r.relative_path == "deploy-old.md")
    n_adjust = s.conn.execute(
        "SELECT count(*) FROM policy_adjustments WHERE source_root_id = ? AND relative_path = ?",
        (old.source_root_id, old.relative_path),
    ).fetchone()[0]
    n_signals = s.conn.execute(
        "SELECT count(*) FROM derived_signals WHERE source_root_id = ? AND relative_path = ?",
        (old.source_root_id, old.relative_path),
    ).fetchone()[0]
    assert len(old.policy_adjustments) == n_adjust and len(old.derived_signals) == n_signals
    for r in resp.results:
        assert isinstance(r.metadata_basis, dict) and r.metadata_basis
        assert isinstance(r.policy_adjustments, list) and isinstance(r.derived_signals, list)
        assert set(r.score_breakdown) == set(FEATURES)
        for feature in r.score_breakdown.values():
            assert set(feature) == {"raw", "normalized", "weight"}
        assert r.content_group_id and r.duplicate_count == 1 and r.snippet
        assert r.configured_retrieval_policy and r.effective_retrieval_policy and r.source_kind
        assert r.canonical_path and r.start_line <= r.end_line and isinstance(r.heading_path, list)
    assert old.effective_retrieval_policy == "manual-only" and old.lifecycle == "superseded"
    assert resp.ranker_version.startswith("r1-") and resp.scored_at == T0.isoformat() and resp.scope == "default"


def test_source_kinds_filter(s):
    resp = s.run("small reviewable commits", filters=SearchFilters(frozenset({"claude_auto_memory"})))
    assert resp.results == []


def test_search_on_missing_index_is_index_unavailable(indexed_project, clock):
    indexed_project.db_path.unlink()
    with pytest.raises(QueryError) as info:
        search("anything here", ProjectContext.NONE, "default", NO_FILTERS, 10, "manual",
               config=indexed_project.config, layout=indexed_project.layout, ranker=RANKER, clock=clock)
    assert info.value.code == INDEX_UNAVAILABLE


def test_main_checkout_copy_wins_the_representative_tie(tmp_path, clock, gitutil):
    # Spec 5.3 rule 2. The same plan lives in a discovered repo (superpowers_docs, authority artifact) and in a
    # static codex_rollout_summaries root (ceiling artifact) with equal authority and policy, neither canonical.
    # The static id "a-copy" sorts before "superpowers_docs:repo:...", so authority and id order both favour it:
    # only is_main_checkout can pick the repo copy. (Ambiguous/git_error repos make a rebuild fail, so every
    # indexed repo document comes from an 'ok' repo; the static copy is the only way to have a non-main twin.)
    body = "# Plan\n\nMainline checkout rollout plan shared with a mirror.\n"
    scan = tmp_path / "scan"
    repo = scan / "main"
    gitutil.init_repo(repo)
    plan = repo / "docs" / "superpowers" / "plans" / "plan.md"
    plan.parent.mkdir(parents=True)
    plan.write_text(body, encoding="utf-8")
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    (mirror / "plan.md").write_text(body, encoding="utf-8")

    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    shutil.copy(SHIPPED_CONFIG / "source-policies.yaml", config_dir / "source-policies.yaml")
    (config_dir / "metadata-overrides.yaml").write_text(
        yaml.safe_dump({"documents": {}, "project_aliases": {"claude_project_slug": {}}}), encoding="utf-8"
    )
    state = tmp_path / "state"
    local = {
        "roots": [{"source_root_id": "a-copy", "kind": "codex_rollout_summaries", "path": str(mirror),
                   "canonical": False, "required": True}],
        "scan_roots": [{"scan_root_id": "scan", "path": str(scan), "max_depth": 3, "exclude_dirs": [],
                        "follow_symlinks": False}],
        "discovered_sources": [{"kind": "superpowers_docs", "scan_root_id": "scan"}],
        "wake": {}, "state_dir": str(state), "db_path": str(state / "index.db"),
    }
    local_path = tmp_path / "sources.local.yaml"
    local_path.write_text(yaml.safe_dump(local), encoding="utf-8")
    config = load_config(config_dir, local_path)
    StateLayout(state).ensure_dirs()
    built = sync.rebuild(config)
    assert built.outcome == "succeeded", built

    conn = sqlite3.connect(config.local.db_path)
    rows = conn.execute(
        "SELECT source_root_id, authority, effective_retrieval_policy, content_group_id FROM documents ORDER BY 1"
    ).fetchall()
    conn.close()
    assert len(rows) == 2 and rows[0][0] == "a-copy" and rows[1][0].startswith("superpowers_docs:repo:"), rows
    assert rows[0][1:3] == rows[1][1:3] and rows[0][3] == rows[1][3], rows  # equal authority/policy, one group

    with read_snapshot(config.local.db_path) as (conn, meta):
        fresh = observe_freshness(config, StateLayout(config.local.state_dir), meta, clock=clock)
        resp = run_search(
            conn, query="rollout", project_context=ProjectContext.NONE, scope="all", filters=NO_FILTERS, limit=10,
            mode="manual", freshness=fresh, canonical_root_ids=frozenset(), ranker=RANKER, now=T0,
        )
    assert [(r.source_root_id, r.duplicate_count) for r in resp.results] == [(rows[1][0], 2)]


@pytest.mark.parametrize("scope", ["bogus", "", None, "ALL"])
def test_search_rejects_unknown_scope(s, scope):
    # An unknown scope used to skip the project filter and widen to every project.
    with pytest.raises(QueryError) as exc:
        s.run("blue green", ctx=s.alpha(), scope=scope)
    assert exc.value.code == INVALID_ARGUMENTS


@pytest.mark.parametrize("mode", ["MANUAL", "x", "", None])
def test_search_rejects_unknown_mode(s, mode):
    with pytest.raises(QueryError) as exc:
        s.run("blue green", ctx=s.alpha(), mode=mode)
    assert exc.value.code == INVALID_ARGUMENTS


HOSTILE_QUERIES = [
    '"', 'a" OR "b', "x AND y OR z", "NEAR(a b)", "NEAR(", "abc*", "*", "^head", "col:val", "a\x00b\x07c\x1b[0m",
    "lone\ud800surrogate", "z" * 5000, "deploy " * 800, "'; DROP TABLE chunks; --", "%_\\",
    *[a + b for a in "ab" for b in "ab"], "a", "ab", "資", "資料", "　", "",
]


@pytest.mark.parametrize("mode", ["auto", "manual"])
@pytest.mark.parametrize("query", HOSTILE_QUERIES, ids=lambda q: repr(q[:20]))
def test_hostile_queries_never_raise_or_match_an_empty_pattern(s, query, mode):
    statements: list[str] = []
    s.conn.set_trace_callback(statements.append)
    try:
        s.run(query, ctx=s.alpha(), mode=mode, scope="all")
    finally:
        s.conn.set_trace_callback(None)
    for stmt in statements:
        if "MATCH" in stmt:
            assert "MATCH ''" not in stmt and "MATCH ?" not in stmt, stmt


def _record_data_source(case_id: str, test_id: str, mode: str, detail: str) -> None:
    """Append a BDD data-source audit record to $AC_RUN_DIR/data-sources.jsonl when running under ac_trace."""
    run_dir = os.environ.get("AC_RUN_DIR", "").strip()
    if not run_dir:
        return
    out_path = Path(run_dir) / "data-sources.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    record = {"case": case_id, "test": test_id, "mode": mode, "detail": detail}
    with out_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def test_ACTR_S02_2_query_status_distinguishes_empty_and_truncated_states_with_zero_sql_on_skipped(s):
    _record_data_source(
        "ACTR_S02_2",
        "tests.query.test_search::test_ACTR_S02_2_query_status_distinguishes_empty_and_truncated_states_with_zero_sql_on_skipped",
        "fake",
        "writer-indexed project with SQL trace callback for query_status states (no_searchable_terms, truncated, no_match, ok)",
    )
    # 1. All-short-terms query: 0 SQL statements executed and query_status == "no_searchable_terms"
    statements: list[str] = []
    s.conn.set_trace_callback(statements.append)
    try:
        resp_skipped = s.run("Go CI", mode="manual")
    finally:
        s.conn.set_trace_callback(None)
    # AC-ASSERT: ACTR_S02_2 query_status distinguishes no_searchable_terms (0 SQL), truncated, no_match, and ok
    assert statements == []
    assert resp_skipped.results == []
    assert resp_skipped.query_status == "no_searchable_terms"

    # 2. Over 16 distinct valid terms (with matching and non-matching variants) and >1000 char query
    many_with_hit = "small " + " ".join(f"extra{i:02d}" for i in range(16))
    resp_trunc_hit = s.run(many_with_hit, mode="manual")
    assert resp_trunc_hit.query_status == "truncated"

    many_no_hit = " ".join(f"unmatched{i:02d}" for i in range(17))
    resp_trunc_miss = s.run(many_no_hit, mode="manual")
    assert resp_trunc_miss.results == []
    assert resp_trunc_miss.query_status == "truncated"

    long_query = "small " + ("z" * 1050)
    resp_trunc_chars = s.run(long_query, mode="manual")
    assert resp_trunc_chars.query_status == "truncated"

    # 3. Valid searchable term with no matches
    resp_no_match = s.run("nonexistent_zephyr_token", mode="manual")
    assert resp_no_match.results == []
    assert resp_no_match.query_status == "no_match"

    # 4. Normal matching query
    resp_ok = s.run("small reviewable commits", mode="manual")
    assert len(resp_ok.results) >= 1
    assert resp_ok.query_status == "ok"
