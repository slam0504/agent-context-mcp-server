"""Plan 4 Task 5: absolute query deadline (`deadline_at`, a time.monotonic() value)."""
from __future__ import annotations

import dataclasses
import sqlite3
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
LIKE_QUERY = "同步"  # a 2-character CJK fragment routes to LIKE, and only in manual mode


def _mode(query):
    return "manual" if query == LIKE_QUERY else "auto"


def _run(project, clock, query, **kwargs):
    canonical = frozenset(r.source_root_id for r in project.config.local.roots if r.canonical)
    with read_snapshot(project.db_path) as (conn, meta):
        freshness = observe_freshness(project.config, project.layout, meta, clock=clock)
        return run_search(
            conn, query=query, project_context=ProjectContext.NONE, scope="default", filters=SearchFilters(),
            limit=10, mode=_mode(query), freshness=freshness, canonical_root_ids=canonical, ranker=RANKER, now=T0, **kwargs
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


@pytest.mark.parametrize(("query", "marker"), [(FTS_QUERY, "chunks_fts MATCH"), (LIKE_QUERY, "LIKE ?")])
def test_progress_handler_aborts_the_running_phase(indexed_project, clock, monkeypatch, query, marker):
    """Deterministic and independent of time.monotonic(): the deadline is far away (the pre-check passes) and
    the Deadline object is forced to read as expired only from the moment the phase's statement starts. The
    statement itself must then be interrupted by the SQLite progress handler; without the handler it would
    finish normally, so the recorded error would be missing."""
    armed = {"on": False}
    monkeypatch.setattr(engine._Deadline, "expired", lambda self: armed["on"])
    monkeypatch.setattr(engine._Deadline, "absolute_expired", lambda self: armed["on"])
    statement_errors: list[Exception] = []
    real_fetch = engine._fetch

    def spy(conn, sql, params):
        if marker not in sql:
            return real_fetch(conn, sql, params)
        armed["on"] = True
        try:
            return real_fetch(conn, sql, params)
        except sqlite3.OperationalError as exc:
            statement_errors.append(exc)
            raise

    monkeypatch.setattr(engine, "_fetch", spy)
    canonical = frozenset(r.source_root_id for r in indexed_project.config.local.roots if r.canonical)
    with read_snapshot(indexed_project.db_path) as (conn, meta):
        freshness = observe_freshness(indexed_project.config, indexed_project.layout, meta, clock=clock)
        with pytest.raises(QueryError) as caught:
            run_search(
                conn, query=query, project_context=ProjectContext.NONE, scope="default", filters=SearchFilters(),
                limit=10, mode=_mode(query), freshness=freshness, canonical_root_ids=canonical, ranker=RANKER, now=T0,
                deadline_at=time.monotonic() + 3600,
            )
        assert caught.value.code == DEADLINE_EXCEEDED
        assert len(statement_errors) == 1 and "interrupt" in str(statement_errors[0]).lower()
        # The handler is uninstalled after the abort: a long statement on the same connection still completes.
        assert conn.execute("SELECT COUNT(*) FROM chunks a, chunks b, chunks c").fetchone()[0] > 0
