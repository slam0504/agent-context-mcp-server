"""Plan 3 Task 6: run_get / get. Uses the real writer-built `indexed_project` (see its docstring) and small
dedicated indexes (built through the real writer) for long-line and chunk-boundary cases."""
from __future__ import annotations

import dataclasses
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from agent_context.config.loader import load_config
from agent_context.query.context import ProjectContext
from agent_context.query.engine import SearchFilters, document_segments, run_get, run_search
from agent_context.query.errors import INDEX_UNAVAILABLE, INVALID_ARGUMENTS, NOT_FOUND, NOT_REPRESENTATIVE, QueryError
from agent_context.query.ranker import load_ranker_config
from agent_context.query.snapshot import observe_freshness, read_snapshot
from agent_context.runtime.statefiles import StateLayout
from agent_context.store import sync

SHIPPED_CONFIG = Path(__file__).resolve().parent.parent.parent / "config"
T0 = datetime(2026, 10, 8, 0, 0, 0, tzinfo=timezone.utc)
RANKER = load_ranker_config(SHIPPED_CONFIG)


class Getter:
    def __init__(self, config, db_path, conn, meta, clock, project=None):
        self.project, self.conn, self.config = project, conn, config
        self.freshness = observe_freshness(config, StateLayout(config.local.state_dir), meta, clock=clock)
        self.canonical = frozenset(r.source_root_id for r in config.local.roots if r.canonical)

    def run(self, root, rel, *, line_range=None, max_chars=20_000, ctx=ProjectContext.NONE, scope="default", mode="auto"):
        return run_get(
            self.conn, root, rel, line_range, max_chars, project_context=ctx, scope=scope, mode=mode,
            freshness=self.freshness, canonical_root_ids=self.canonical,
        )

    def alpha(self):
        return ProjectContext("project", frozenset({self.project.project_ids["alpha"]}), True)

    def slug(self, name):
        row = self.conn.execute(
            "SELECT relative_path FROM documents WHERE source_root_id = 'claude-auto-memory' AND relative_path LIKE ?",
            (f"%/{name}",),
        ).fetchall()
        return sorted(r[0] for r in row)


@pytest.fixture
def g(indexed_project, clock):
    with read_snapshot(indexed_project.db_path) as (conn, meta):
        yield Getter(indexed_project.config, indexed_project.db_path, conn, meta, clock, indexed_project)


def _code(call):
    with pytest.raises(QueryError) as exc:
        call()
    return exc.value


def test_get_excluded_is_not_found(g):
    assert _code(lambda: g.run("approved-memory", "excluded-note.md", scope="all", mode="manual")).code == NOT_FOUND


def test_get_manual_only_in_auto_mode_is_not_found(g):
    assert _code(lambda: g.run("review-memory", "manual-only.md")).code == NOT_FOUND
    assert g.run("review-memory", "manual-only.md", mode="manual").document.relative_path == "manual-only.md"


def test_get_other_project_doc_with_default_scope_is_not_found(g):
    beta = g.slug("beta-hint.md")[0]
    assert _code(lambda: g.run("claude-auto-memory", beta, ctx=g.alpha())).code == NOT_FOUND
    assert g.run("claude-auto-memory", beta, ctx=g.alpha(), scope="all").document.project_id == g.project.project_ids["beta"]


def test_not_found_messages_are_identical_for_hidden_and_missing(g):
    beta = g.slug("beta-hint.md")[0]
    errors = [
        _code(lambda: g.run("approved-memory", "excluded-note.md", scope="all", mode="manual")),
        _code(lambda: g.run("review-memory", "manual-only.md")),
        _code(lambda: g.run("claude-auto-memory", beta, ctx=g.alpha())),
        _code(lambda: g.run("approved-memory", "does-not-exist.md")),
    ]
    assert {(e.code, e.message) for e in errors} == {(NOT_FOUND, errors[0].message)}
    assert all("approved-memory" not in e.message and "excluded-note" not in e.message for e in errors)


def test_get_non_representative_copy_points_to_representative(g):
    rel = g.conn.execute("SELECT relative_path FROM documents WHERE source_root_id = 'a-auto-plain'").fetchone()[0]
    err = _code(lambda: g.run("a-auto-plain", rel, ctx=g.alpha()))
    assert err.code == NOT_REPRESENTATIVE
    assert f"z-auto-canon:{rel}" in err.message
    assert str(g.config.local.roots[0].path) not in err.message
    assert str(g.project.approved_dir.parent) not in err.message
    ok = g.run("z-auto-canon", rel, ctx=g.alpha())
    assert ok.document.duplicate_count == 2 and ok.segments


def test_out_of_scope_copy_is_not_found_even_if_in_scope_copy_exists(g):
    alpha, beta = g.slug("shared-hint.md")  # alpha slug and beta slug copies, identical content
    rows = {r[0]: r[1] for r in g.conn.execute(
        "SELECT relative_path, project_id FROM documents WHERE relative_path IN (?, ?)", (alpha, beta))}
    in_scope = next(p for p, pid in rows.items() if pid == g.project.project_ids["alpha"])
    out_scope = next(p for p, pid in rows.items() if pid == g.project.project_ids["beta"])
    err = _code(lambda: g.run("claude-auto-memory", out_scope, ctx=g.alpha()))
    assert err.code == NOT_FOUND  # scope check precedes the representative check
    # the in-scope copy is the only eligible one, so it is the representative itself
    assert g.run("claude-auto-memory", in_scope, ctx=g.alpha()).document.duplicate_count == 1


def test_approved_non_representative_mirror_copy_is_hidden_in_auto_and_pointed_in_manual(g):
    assert _code(lambda: g.run("a-mirror", "identical.md")).code == NOT_FOUND
    err = _code(lambda: g.run("a-mirror", "identical.md", mode="manual"))
    assert err.code == NOT_REPRESENTATIVE and "approved-memory:identical.md" in err.message


@pytest.mark.parametrize("max_chars", [0, -1, 50_001, True, 1.5])
def test_invalid_max_chars(g, max_chars):
    assert _code(lambda: g.run("approved-memory", "global-style.md", max_chars=max_chars)).code == INVALID_ARGUMENTS


@pytest.mark.parametrize("rng", [(0, 3), (5, 4), (-1, 2), (1.0, 2), (True, 2), (1, 2, 3)])
def test_invalid_line_range(g, rng):
    assert _code(lambda: g.run("approved-memory", "global-style.md", line_range=rng)).code == INVALID_ARGUMENTS


def _index(tmp_path: Path, files: dict[str, str], clock):
    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    shutil.copy(SHIPPED_CONFIG / "source-policies.yaml", config_dir / "source-policies.yaml")
    (config_dir / "metadata-overrides.yaml").write_text(
        yaml.safe_dump({"documents": {}, "project_aliases": {"claude_project_slug": {}}}), encoding="utf-8"
    )
    src = tmp_path / "src"
    src.mkdir()
    for name, body in files.items():
        (src / name).write_text(f"---\nname: {Path(name).stem}\n---\n{body}", encoding="utf-8")
    state = tmp_path / "state"
    local = {
        "roots": [{"source_root_id": "only", "kind": "approved_memory", "path": str(src), "canonical": True, "required": True}],
        "scan_roots": [], "discovered_sources": [], "wake": {},
        "state_dir": str(state), "db_path": str(state / "index.db"),
    }
    local_path = tmp_path / "sources.local.yaml"
    local_path.write_text(yaml.safe_dump(local), encoding="utf-8")
    config = load_config(config_dir, local_path)
    StateLayout(state).ensure_dirs()
    assert sync.rebuild(config).outcome == "succeeded"
    with read_snapshot(config.local.db_path) as (conn, meta):
        yield Getter(config, config.local.db_path, conn, meta, clock)


@pytest.fixture
def small(tmp_path, clock, request):
    yield from _index(tmp_path, request.param, clock)


def _lines(n):
    return "".join(f"line {i} of the log\n" for i in range(1, n + 1))


@pytest.mark.parametrize("small", [{"d.md": _lines(70)}], indirect=True)
def test_line_range_returns_overlapping_segments_with_their_line_numbers(small):
    full = small.run("only", "d.md")
    assert len(full.segments) == 1 and full.requested_range is None
    seg = full.segments[0]
    first, last = seg.start_line, seg.end_line
    assert last - first >= 65  # one chunk spans the whole body
    resp = small.run("only", "d.md", line_range=(first + 40, first + 40))
    assert [(g.start_line, g.end_line) for g in resp.segments] == [(first, last)]
    assert resp.requested_range == (first + 40, first + 40) and resp.covered_range == (first, last)
    assert resp.segments[0].text == seg.text and not resp.truncated


@pytest.mark.parametrize("small", [{"d.md": "x" * 4000 + "\n"}], indirect=True)
def test_long_line_segments_are_returned_separately_not_joined(small):
    resp = small.run("only", "d.md")
    assert len(resp.segments) == 3
    assert len({(g.start_line, g.end_line) for g in resp.segments}) == 1
    assert all(g.start_line == g.end_line for g in resp.segments)
    assert [g.ordinal for g in resp.segments] == sorted(g.ordinal for g in resp.segments)
    assert "".join(g.text for g in resp.segments) == "x" * 4000


@pytest.mark.parametrize("small", [{"d.md": "A" * 1500 + " " * 1500 + "B" * 1000 + "\n"}], indirect=True)
def test_blank_middle_piece_is_absent_and_not_reconstructed(small):
    resp = small.run("only", "d.md")
    assert [len(g.text) for g in resp.segments] == [1500, 1000]
    assert len({g.start_line for g in resp.segments}) == 1
    assert all(" " * 2 not in g.text for g in resp.segments)
    assert [g.text for g in resp.segments] == ["A" * 1500, "B" * 1000]


@pytest.mark.parametrize("small", [{"d.md": _lines(5)}], indirect=True)
def test_range_with_no_overlap_returns_no_segments(small):
    resp = small.run("only", "d.md", line_range=(900, 950))
    assert resp.segments == [] and resp.covered_range is None and not resp.truncated
    assert resp.requested_range == (900, 950) and resp.document.relative_path == "d.md"


@pytest.mark.parametrize("small", [{"d.md": "x" * 4000 + "\n"}], indirect=True)
def test_truncation_cuts_the_last_segment_and_marks_truncated(small):
    resp = small.run("only", "d.md", max_chars=2000)
    assert [len(g.text) for g in resp.segments] == [1500, 500] and resp.truncated
    exact = small.run("only", "d.md", max_chars=3000)  # first two segments fit exactly, third does not
    assert [len(g.text) for g in exact.segments] == [1500, 1500] and exact.truncated
    whole = small.run("only", "d.md", max_chars=4000)
    assert [len(g.text) for g in whole.segments] == [1500, 1500, 1000] and not whole.truncated
    assert resp.covered_range == (resp.segments[0].start_line, resp.segments[0].end_line)


def test_get_carries_same_provenance_as_search(g):
    found = run_search(
        g.conn, query="deployment procedure", project_context=ProjectContext.NONE, scope="default", filters=SearchFilters(),
        limit=10, mode="manual", freshness=g.freshness, canonical_root_ids=g.canonical, ranker=RANKER, now=T0,
    ).results
    old = next(r for r in found if r.relative_path == "deploy-old.md")
    doc = g.run("approved-memory", "deploy-old.md", mode="manual").document
    assert old.policy_adjustments and old.metadata_basis  # the comparison is not vacuous
    for field in dataclasses.fields(old):
        if field.name in {"score", "score_breakdown", "snippet", "heading_path", "start_line", "end_line"}:
            continue
        assert getattr(doc, field.name) == getattr(old, field.name), field.name
    assert doc.score == 0.0 and doc.score_breakdown == {} and doc.snippet == ""
    resp = g.run("approved-memory", "deploy-old.md", mode="manual")
    assert resp.scope == "default" and resp.freshness is g.freshness and resp.project_context == ProjectContext.NONE


def test_document_segments_matches_stored_chunks(g):
    segs = document_segments(g.conn, "approved-memory", "global-style.md")
    rows = g.conn.execute(
        "SELECT ordinal, start_line, end_line, text FROM chunks WHERE source_root_id = 'approved-memory' "
        "AND relative_path = 'global-style.md' ORDER BY ordinal"
    ).fetchall()
    assert [(s.ordinal, s.start_line, s.end_line, s.text) for s in segs] == rows and segs
    assert document_segments(g.conn, "approved-memory", "nope.md") == []


def test_online_get_and_unavailable_index(indexed_project, clock, tmp_path):
    from agent_context.query import get

    resp = get("approved-memory", "global-style.md", None, 20_000, ProjectContext.NONE, "default", "auto", config=indexed_project.config,
               layout=indexed_project.layout, clock=clock)
    assert resp.segments and resp.document.source_root_id == "approved-memory"
    indexed_project.db_path.unlink()
    err = _code(lambda: get("approved-memory", "global-style.md", None, 20_000, ProjectContext.NONE, "default", "auto", config=indexed_project.config,
                            layout=indexed_project.layout, clock=clock))
    assert err.code == INDEX_UNAVAILABLE


def _stale(g):
    return dataclasses.replace(g.freshness, observed_state="requested", stale=True)


def _run_stale(g, root, rel, **kw):
    g.freshness = _stale(g)
    return g.run(root, rel, **kw)


def test_auto_mode_get_on_stale_index_hides_segments(g):
    resp = _run_stale(g, "approved-memory", "global-style.md")
    assert resp.segments == [] and resp.covered_range is None and resp.truncated is False
    assert resp.freshness.stale is True and resp.document.relative_path == "global-style.md"


def test_manual_mode_get_on_stale_index_returns_segments_marked_stale(g):
    resp = _run_stale(g, "approved-memory", "global-style.md", mode="manual")
    assert resp.segments and resp.covered_range is not None and resp.freshness.stale is True


def test_access_errors_are_unchanged_under_auto_and_stale(g):
    beta = g.slug("beta-hint.md")[0]
    g.freshness = _stale(g)
    assert _code(lambda: g.run("review-memory", "manual-only.md")).code == NOT_FOUND
    assert _code(lambda: g.run("claude-auto-memory", beta, ctx=g.alpha())).code == NOT_FOUND
    assert _code(lambda: g.run("approved-memory", "nope.md")).code == NOT_FOUND
    rel = g.conn.execute("SELECT relative_path FROM documents WHERE source_root_id = 'a-auto-plain'").fetchone()[0]
    assert _code(lambda: g.run("a-auto-plain", rel, ctx=g.alpha())).code == NOT_REPRESENTATIVE
    assert _code(lambda: g.run("approved-memory", "global-style.md", line_range=(0, 1))).code == INVALID_ARGUMENTS


@pytest.mark.parametrize("rng", [5, "1-2", (1,), [1], 3.5, [3, "5"], [3, 5.0], [True, 5]])
def test_malformed_line_range_is_invalid_arguments_not_typeerror(g, rng):
    assert _code(lambda: g.run("approved-memory", "global-style.md", line_range=rng)).code == INVALID_ARGUMENTS


def test_list_line_range_is_accepted_and_stored_as_tuple(g):
    resp = g.run("approved-memory", "global-style.md", line_range=[1, 99])
    assert resp.requested_range == (1, 99) and isinstance(resp.requested_range, tuple) and resp.segments


def test_get_has_no_parameter_defaults_beyond_search_style():
    import inspect
    from agent_context.query import get

    params = inspect.signature(get).parameters
    assert all(p.default is inspect.Parameter.empty for p in params.values())


@pytest.mark.parametrize("scope", ["bogus", "", None, "ALL"])
def test_get_rejects_unknown_scope(g, scope):
    # beta's own document is out of alpha's default scope; an unknown scope must not widen to it.
    beta = g.slug("beta-hint.md")[0]
    assert _code(lambda: g.run("claude-auto-memory", beta, ctx=g.alpha(), scope="default")).code == NOT_FOUND
    assert _code(lambda: g.run("claude-auto-memory", beta, ctx=g.alpha(), scope=scope)).code == INVALID_ARGUMENTS


@pytest.mark.parametrize("mode", ["MANUAL", "x", "", None])
def test_get_rejects_unknown_mode(g, mode):
    assert _code(lambda: g.run("review-memory", "manual-only.md", mode=mode)).code == INVALID_ARGUMENTS
