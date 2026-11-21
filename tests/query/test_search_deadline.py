"""Plan 4 Task 5: absolute query deadline (`deadline_at`, a time.monotonic() value)."""
from __future__ import annotations

import dataclasses
import itertools
import time
from datetime import datetime, timezone

import pytest

from agent_context.query import engine
from agent_context.query.context import ProjectContext
from agent_context.query.engine import SearchFilters, run_search
from agent_context.query.errors import DEADLINE_EXCEEDED, QueryError
from agent_context.query.ranker import load_ranker_config
from agent_context.query.snapshot import observe_freshness, read_snapshot
from tests.query.conftest import SHIPPED_CONFIG

T0 = datetime(2026, 10, 8, 0, 0, 0, tzinfo=timezone.utc)
RANKER = load_ranker_config(SHIPPED_CONFIG)
FTS_QUERY = "deployment procedure"
LIKE_QUERY = "資料同步"


def _run(project, clock, query, **kwargs):
    canonical = frozenset(r.source_root_id for r in project.config.local.roots if r.canonical)
    with read_snapshot(project.db_path) as (conn, meta):
        freshness = observe_freshness(project.config, project.layout, meta, clock=clock)
        return run_search(
            conn, query=query, project_context=ProjectContext.NONE, scope="default", filters=SearchFilters(),
            limit=10, mode="auto", freshness=freshness, canonical_root_ids=canonical, ranker=RANKER, now=T0, **kwargs
        )


def test_deadline_error_code_value():
    assert DEADLINE_EXCEEDED == "deadline_exceeded"


@pytest.mark.parametrize("query", [FTS_QUERY, LIKE_QUERY])
def test_expired_deadline_raises_and_returns_nothing(indexed_project, clock, query):
    assert _run(indexed_project, clock, query).results  # the query itself would succeed
    with pytest.raises(QueryError) as caught:
        _run(indexed_project, clock, query, deadline_at=time.monotonic() - 1)
    assert caught.value.code == DEADLINE_EXCEEDED


@pytest.mark.parametrize("query", [FTS_QUERY, LIKE_QUERY])
def test_no_deadline_keeps_plan3_results_identical(indexed_project, clock, query):
    plain = _run(indexed_project, clock, query)
    with_none = _run(indexed_project, clock, query, deadline_at=None)
    far = _run(indexed_project, clock, query, deadline_at=time.monotonic() + 3600)
    assert plain.results
    assert [dataclasses.asdict(r) for r in with_none.results] == [dataclasses.asdict(r) for r in plain.results]
    assert [dataclasses.asdict(r) for r in far.results] == [dataclasses.asdict(r) for r in plain.results]
    assert with_none.like_truncated == plain.like_truncated


@pytest.mark.parametrize("query", [FTS_QUERY, LIKE_QUERY])
def test_deadline_expiring_mid_query_aborts_the_running_phase(indexed_project, clock, monkeypatch, query):
    """The first clock read (the pre-check) is before the deadline; every later read, including the ones
    made by the SQLite progress handler, is after it, so only the handler can abort the statement."""
    reads = itertools.count()
    monkeypatch.setattr(engine.time, "monotonic", lambda: 0.0 if next(reads) < 2 else 100.0)
    with pytest.raises(QueryError) as caught:
        _run(indexed_project, clock, query, deadline_at=10.0)
    assert caught.value.code == DEADLINE_EXCEEDED
