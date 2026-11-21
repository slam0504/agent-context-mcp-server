"""Plan 4 Task 5: hint fields on SearchResult (title, summary, content_hash, doc_timestamp(_source))."""
from __future__ import annotations

from datetime import datetime, timezone

from agent_context.query.context import ProjectContext
from agent_context.query.engine import SearchFilters, run_get, run_search
from agent_context.query.ranker import load_ranker_config
from agent_context.query.snapshot import observe_freshness, read_snapshot
from agent_context.store import sync
from tests.query.conftest import SHIPPED_CONFIG

T0 = datetime(2026, 10, 8, 0, 0, 0, tzinfo=timezone.utc)
RANKER = load_ranker_config(SHIPPED_CONFIG)


def _search(project, clock, query, *, mode="auto"):
    canonical = frozenset(r.source_root_id for r in project.config.local.roots if r.canonical)
    with read_snapshot(project.db_path) as (conn, meta):
        freshness = observe_freshness(project.config, project.layout, meta, clock=clock)
        response = run_search(
            conn, query=query, project_context=ProjectContext.NONE, scope="default", filters=SearchFilters(),
            limit=10, mode=mode, freshness=freshness, canonical_root_ids=canonical, ranker=RANKER, now=T0,
        )
        stored = {
            (root, rel): row
            for root, rel, row in (
                (r[0], r[1], r[2:])
                for r in conn.execute(
                    "SELECT source_root_id, relative_path, content_hash, title, summary, doc_timestamp, "
                    "doc_timestamp_source FROM documents"
                )
            )
        }
        return response, stored


def test_results_carry_title_summary_content_hash_and_timestamp_source(indexed_project, clock):
    response, stored, *_ = _search(indexed_project, clock, "small reviewable commits")
    hit = next(r for r in response.results if r.relative_path == "global-style.md")
    content_hash, title, summary, doc_timestamp, source = stored[(hit.source_root_id, hit.relative_path)]
    assert hit.content_hash == content_hash and len(content_hash) > 8
    assert hit.title == title == "global-style"
    assert hit.summary == summary
    assert hit.doc_timestamp == doc_timestamp
    assert hit.doc_timestamp_source == source


def test_verified_on_document_reports_frontmatter_source(indexed_project, clock):
    path = indexed_project.approved_dir / "verified.md"
    path.write_text(
        "---\nname: verified\nverified_on: 2026-09-01\n---\nQuarterly zebra audit procedure.\n", encoding="utf-8"
    )
    assert sync.reconcile(indexed_project.config).outcome == "succeeded"
    response, *_ = _search(indexed_project, clock, "zebra audit procedure")
    hit = next(r for r in response.results if r.relative_path == "verified.md")
    assert hit.doc_timestamp_source == "frontmatter.verified_on"
    assert hit.doc_timestamp == "2026-09-01"


def test_get_document_carries_the_same_hint_fields(indexed_project, clock):
    response, *_ = _search(indexed_project, clock, "small reviewable commits")
    hit = next(r for r in response.results if r.relative_path == "global-style.md")
    canonical = frozenset(r.source_root_id for r in indexed_project.config.local.roots if r.canonical)
    with read_snapshot(indexed_project.db_path) as (conn, meta):
        freshness = observe_freshness(indexed_project.config, indexed_project.layout, meta, clock=clock)
        got = run_get(
            conn, hit.source_root_id, hit.relative_path, None, 1000, project_context=ProjectContext.NONE,
            scope="default", mode="auto", freshness=freshness, canonical_root_ids=canonical,
        )
    for name in ("title", "summary", "content_hash", "doc_timestamp", "doc_timestamp_source"):
        assert getattr(got.document, name) == getattr(hit, name)
    assert got.document.content_hash
