"""Plan 3 Task 6: run_get / get. Uses the real writer-built `indexed_project` (see its docstring) and small
dedicated indexes (built through the real writer) for long-line and chunk-boundary cases."""
from __future__ import annotations

import dataclasses
import json
import os
import re
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from agent_context.config.loader import load_config
from agent_context.ownership.git import git_info
from agent_context.ownership.resolver import repo_project_id
from agent_context.ownership.slug import claude_slug
from agent_context.query.context import ProjectContext
from agent_context.query.engine import (
    MAX_GET_CHARS,
    GetResponse,
    SearchFilters,
    _build_result,
    _fetch,
    _is_int,
    _rep_cte,
    _validate_scope_mode,
    document_segments,
    run_get,
    run_search,
)
from agent_context.query.errors import INDEX_UNAVAILABLE, INVALID_ARGUMENTS, NOT_FOUND, NOT_REPRESENTATIVE, QueryError
from agent_context.query.ranker import load_ranker_config
from agent_context.query.snapshot import Freshness, observe_freshness, read_snapshot
from agent_context.runtime.statefiles import StateLayout
from agent_context.store import sync
from agent_context.store.schema import SCHEMA_VERSION, create_schema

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


def test_ACTR_S02_1_truncated_multiline_segment_recomputes_covered_range(tmp_path, clock):
    _record_data_source(
        "ACTR_S02_1",
        "tests.query.test_get::test_ACTR_S02_1_truncated_multiline_segment_recomputes_covered_range",
        "fake",
        "writer-indexed multi-line segment truncation via run_get at single-line, newline-boundary, and zero-remaining boundaries",
    )
    preface_lines = ["# Preface heading\n"] + [f"preface line {i:02d} filler\n" for i in range(5, 15)]
    section_line_15 = "## Section fifteen heading over twenty five chars"
    section_line_16 = "body line 16 padding text for truncation check"
    section_lines = [section_line_15, section_line_16] + [
        f"body line {i:02d} padding text for truncation check" for i in range(17, 25)
    ]
    next_lines = ["## Section twenty five heading over twenty five chars"] + [
        f"tail line {i:02d} padding text for truncation check" for i in range(26, 31)
    ]
    assert len(section_line_15) >= 25 and len(section_line_16) >= 25
    body = "".join(preface_lines) + "\n".join(section_lines) + "\n" + "\n".join(next_lines)

    gen = _index(tmp_path, {"multi.md": body}, clock)
    getter = next(gen)
    try:
        full = getter.run("only", "multi.md")
        assert [(seg.start_line, seg.end_line) for seg in full.segments] == [(4, 14), (15, 24), (25, 30)]

        # Scenario A: max_chars=20 truncates inside line 15 with no newline in prefix
        # AC-ASSERT: ACTR_S02_1 partial first-line truncation reports Segment.end_line == 15 and covered_range == (15, 15)
        resp_a = getter.run("only", "multi.md", line_range=(15, 24), max_chars=20)
        assert resp_a.truncated is True
        assert len(resp_a.segments) == 1
        assert len(resp_a.segments[0].text) == 20
        assert "\n" not in resp_a.segments[0].text
        assert resp_a.segments[0].start_line == 15
        assert resp_a.segments[0].end_line == 15
        assert resp_a.covered_range == (15, 15)
        assert resp_a.document.start_line == 15
        assert resp_a.document.end_line == 15

        # Scenario B: max_chars ends right after line 16's trailing '\n' (covers lines 15-16, not 17)
        newline_boundary = len(section_line_15) + 1 + len(section_line_16) + 1
        resp_b = getter.run("only", "multi.md", line_range=(15, 24), max_chars=newline_boundary)
        assert resp_b.truncated is True
        assert len(resp_b.segments) == 1
        assert resp_b.segments[0].text.endswith("\n")
        assert resp_b.segments[0].text.count("\n") == 2
        assert resp_b.segments[0].start_line == 15
        assert resp_b.segments[0].end_line == 16
        assert resp_b.covered_range == (15, 16)
        assert resp_b.document.start_line == 15
        assert resp_b.document.end_line == 16

        # Scenario C: across two segments, exact fit on first segment leaves remaining == 0 for second segment
        seg_15_24 = full.segments[1]
        resp_c_zero = getter.run("only", "multi.md", line_range=(15, 30), max_chars=len(seg_15_24.text))
        assert resp_c_zero.truncated is True
        assert len(resp_c_zero.segments) == 1
        assert resp_c_zero.segments[0].start_line == 15
        assert resp_c_zero.segments[0].end_line == 24
        assert resp_c_zero.covered_range == (15, 24)
        assert resp_c_zero.document.start_line == 15
        assert resp_c_zero.document.end_line == 24

        # Scenario C2: across two segments, partial truncation of second segment's first line
        resp_c_part = getter.run("only", "multi.md", line_range=(15, 30), max_chars=len(seg_15_24.text) + 10)
        assert resp_c_part.truncated is True
        assert len(resp_c_part.segments) == 2
        assert (resp_c_part.segments[0].start_line, resp_c_part.segments[0].end_line) == (15, 24)
        assert (resp_c_part.segments[1].start_line, resp_c_part.segments[1].end_line) == (25, 25)
        assert len(resp_c_part.segments[1].text) == 10 and "\n" not in resp_c_part.segments[1].text
        assert resp_c_part.covered_range == (15, 25)
        assert resp_c_part.document.start_line == 15
        assert resp_c_part.document.end_line == 25
    finally:
        gen.close()


def _build_multi_group_index(tmp_path: Path, gitutil):
    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    shutil.copy(SHIPPED_CONFIG / "source-policies.yaml", config_dir / "source-policies.yaml")

    approved = tmp_path / "approved"
    review = tmp_path / "review"
    auto_plain = tmp_path / "auto-plain"
    auto_canon = tmp_path / "auto-canon"
    scan = tmp_path / "scan"
    for d in (approved, review, auto_plain, auto_canon, scan):
        d.mkdir()

    repo_dirs = {name: scan / name for name in ("alpha", "beta")}
    for repo in repo_dirs.values():
        gitutil.init_repo(repo)
    project_ids = {}
    for name, repo in repo_dirs.items():
        info = git_info(repo)
        assert info is not None
        project_ids[name] = repo_project_id(info)

    for i in range(20):
        (approved / f"unrelated-{i:02d}.md").write_text(
            f"---\nname: unrelated-{i:02d}\n---\nUnique global note {i} across distinct content groups.\n",
            encoding="utf-8",
        )

    alpha_slug = claude_slug(repo_dirs["alpha"].resolve())
    beta_slug = claude_slug(repo_dirs["beta"].resolve())
    alpha_mem_plain = auto_plain / alpha_slug / "memory"
    alpha_mem_canon = auto_canon / alpha_slug / "memory"
    beta_mem_plain = auto_plain / beta_slug / "memory"
    for d in (alpha_mem_plain, alpha_mem_canon, beta_mem_plain):
        d.mkdir(parents=True)

    for i in range(5):
        (alpha_mem_plain / f"alpha-unrelated-{i}.md").write_text(
            f"---\nname: alpha-unrelated-{i}\n---\nUnique alpha project note {i} across distinct content groups.\n",
            encoding="utf-8",
        )

    shared_body = (
        "---\nname: shared-group\n---\n"
        "Shared group content across canonical alpha, non-canonical alpha mirror, and beta copy.\n"
    )
    (alpha_mem_canon / "shared-group.md").write_text(shared_body, encoding="utf-8")
    (alpha_mem_plain / "shared-group.md").write_text(shared_body, encoding="utf-8")
    (beta_mem_plain / "shared-group.md").write_text(shared_body, encoding="utf-8")
    (beta_mem_plain / "beta-only.md").write_text(
        "---\nname: beta-only\n---\nIsolated beta project document.\n",
        encoding="utf-8",
    )

    (approved / "excluded-note.md").write_text(
        "---\nname: excluded-note\n---\nExcluded note content.\n",
        encoding="utf-8",
    )
    (review / "manual-only.md").write_text(
        "---\nname: manual-only\n---\nManual-only review note.\n",
        encoding="utf-8",
    )

    overrides = {
        "documents": {"approved-memory": {"excluded-note.md": {"retrieval_policy": "excluded"}}},
        "project_aliases": {"claude_project_slug": {}},
    }
    (config_dir / "metadata-overrides.yaml").write_text(yaml.safe_dump(overrides), encoding="utf-8")

    state = tmp_path / "state"
    local = {
        "roots": [
            {"source_root_id": "approved-memory", "kind": "approved_memory", "path": str(approved), "canonical": True, "required": True},
            {"source_root_id": "review-memory", "kind": "review_memory", "path": str(review), "canonical": False, "required": True},
            {"source_root_id": "a-auto-plain", "kind": "claude_auto_memory", "path": str(auto_plain), "canonical": False, "required": True},
            {"source_root_id": "z-auto-canon", "kind": "claude_auto_memory", "path": str(auto_canon), "canonical": True, "required": True},
        ],
        "scan_roots": [{"scan_root_id": "scan", "path": str(scan), "max_depth": 3, "exclude_dirs": [], "follow_symlinks": False}],
        "discovered_sources": [],
        "wake": {},
        "state_dir": str(state),
        "db_path": str(state / "index.db"),
    }
    local_path = tmp_path / "sources.local.yaml"
    local_path.write_text(yaml.safe_dump(local), encoding="utf-8")
    config = load_config(config_dir, local_path)
    StateLayout(state).ensure_dirs()
    assert sync.rebuild(config).outcome == "succeeded"
    return config, project_ids, alpha_slug, beta_slug


def test_ACP35_S03_1_run_get_checks_primary_key_visibility_first_and_scopes_group_ranking_to_single_content_group(
    tmp_path, clock, gitutil
):
    _record_data_source(
        "ACP35_S03_1",
        "tests.query.test_get::test_ACP35_S03_1_run_get_checks_primary_key_visibility_first_and_scopes_group_ranking_to_single_content_group",
        "fake",
        "writer-indexed multi-group SQLite index (25 distinct groups, 3-copy shared group, excluded, manual-only) with SQL trace and EXPLAIN QUERY PLAN",
    )
    assert SCHEMA_VERSION == 1
    config, project_ids, alpha_slug, beta_slug = _build_multi_group_index(tmp_path, gitutil)
    alpha_ctx = ProjectContext("project", frozenset({project_ids["alpha"]}), True)
    alpha_shared_rel = f"{alpha_slug}/memory/shared-group.md"
    beta_shared_rel = f"{beta_slug}/memory/shared-group.md"
    beta_only_rel = f"{beta_slug}/memory/beta-only.md"

    with read_snapshot(config.local.db_path) as (conn, meta):
        assert conn.execute("SELECT schema_version FROM meta").fetchone()[0] == 1
        distinct_groups = conn.execute("SELECT COUNT(DISTINCT content_group_id) FROM documents").fetchone()[0]
        assert distinct_groups >= 27
        g_shared_rows = conn.execute(
            "SELECT source_root_id, relative_path, project_id, content_group_id "
            "FROM documents WHERE relative_path IN (?, ?)",
            (alpha_shared_rel, beta_shared_rel),
        ).fetchall()
        assert len(g_shared_rows) == 3
        g_shared_ids = {row[3] for row in g_shared_rows}
        assert len(g_shared_ids) == 1
        g_shared = next(iter(g_shared_ids))

        getter = Getter(config, config.local.db_path, conn, meta, clock)
        executed_sql: list[str] = []
        conn.set_trace_callback(executed_sql.append)
        try:
            # AC-ASSERT: ACP35_S03_1 run_get checks PK visibility without window CTE on not_found and restricts representative ranking to target content_group_id
            not_found_calls = [
                lambda: getter.run("approved-memory", "does-not-exist.md", ctx=alpha_ctx),
                lambda: getter.run("a-auto-plain", beta_only_rel, ctx=alpha_ctx),
                lambda: getter.run("approved-memory", "excluded-note.md", ctx=alpha_ctx, scope="all", mode="manual"),
                lambda: getter.run("review-memory", "manual-only.md", ctx=alpha_ctx, mode="auto"),
                lambda: getter.run("a-auto-plain", beta_shared_rel, ctx=alpha_ctx),
            ]
            not_found_errors: list[QueryError] = []
            for call in not_found_calls:
                executed_sql.clear()
                err = _code(call)
                call_sql = list(executed_sql)
                not_found_errors.append(err)
                assert err.code == NOT_FOUND
                doc_selects = [s for s in call_sql if "from documents" in s.lower()]
                assert len(doc_selects) <= 1, call_sql
                assert all("partition by" not in s.lower() for s in call_sql), call_sql

            assert {(e.code, e.message) for e in not_found_errors} == {(NOT_FOUND, not_found_errors[0].message)}
            for forbidden in (
                "approved-memory",
                "review-memory",
                "a-auto-plain",
                "excluded-note",
                "manual-only",
                "beta-only",
                "shared-group",
                "does-not-exist",
            ):
                assert forbidden not in not_found_errors[0].message

            executed_sql.clear()
            non_rep_err = _code(lambda: getter.run("a-auto-plain", alpha_shared_rel, ctx=alpha_ctx))
            non_rep_sql = list(executed_sql)
            assert non_rep_err.code == NOT_REPRESENTATIVE
            assert f"z-auto-canon:{alpha_shared_rel}" in non_rep_err.message
            non_rep_partitions = [s for s in non_rep_sql if "partition by" in s.lower()]
            assert len(non_rep_partitions) <= 1, non_rep_sql
            non_rep_group_queries = [
                s for s in non_rep_sql
                if "partition by" in s.lower() or re.search(r"\bcontent_group_id\s*=", s, re.IGNORECASE)
            ]
            assert len(non_rep_group_queries) == 1, non_rep_sql
            assert re.search(r"\bcontent_group_id\s*=", non_rep_group_queries[0], re.IGNORECASE), non_rep_sql

            executed_sql.clear()
            rep_resp = getter.run("z-auto-canon", alpha_shared_rel, ctx=alpha_ctx)
            rep_sql = list(executed_sql)
            assert rep_resp.document.source_root_id == "z-auto-canon"
            assert rep_resp.document.relative_path == alpha_shared_rel
            assert rep_resp.document.content_group_id == g_shared
            assert rep_resp.document.duplicate_count == 2
            assert rep_resp.segments
            rep_partitions = [s for s in rep_sql if "partition by" in s.lower()]
            assert len(rep_partitions) <= 1, rep_sql
            rep_group_queries = [
                s for s in rep_sql
                if "partition by" in s.lower() or re.search(r"\bcontent_group_id\s*=", s, re.IGNORECASE)
            ]
            assert len(rep_group_queries) == 1, rep_sql
            assert re.search(r"\bcontent_group_id\s*=", rep_group_queries[0], re.IGNORECASE), rep_sql
        finally:
            conn.set_trace_callback(None)

        plan_rows = conn.execute(f"EXPLAIN QUERY PLAN {rep_sql[0]}").fetchall()
        plan_details = " | ".join(str(row[3]) for row in plan_rows)
        assert "SEARCH" in plan_details.upper(), plan_details
        assert "SCAN D" not in plan_details.upper() and "SCAN DOCUMENTS" not in plan_details.upper(), plan_details
        assert (
            "PRIMARY KEY" in plan_details.upper() or "SQLITE_AUTOINDEX_DOCUMENTS" in plan_details.upper()
        ), plan_details


def test_get_main_checkout_beats_static_twin_and_preserves_stale_semantics(tmp_path, clock, gitutil):
    body = "# Plan\n\nMainline checkout rollout plan shared with a static twin.\n"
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
        "roots": [
            {
                "source_root_id": "a-copy",
                "kind": "codex_rollout_summaries",
                "path": str(mirror),
                "canonical": False,
                "required": True,
            }
        ],
        "scan_roots": [
            {"scan_root_id": "scan", "path": str(scan), "max_depth": 3, "exclude_dirs": [], "follow_symlinks": False}
        ],
        "discovered_sources": [{"kind": "superpowers_docs", "scan_root_id": "scan"}],
        "wake": {},
        "state_dir": str(state),
        "db_path": str(state / "index.db"),
    }
    local_path = tmp_path / "sources.local.yaml"
    local_path.write_text(yaml.safe_dump(local), encoding="utf-8")
    config = load_config(config_dir, local_path)
    StateLayout(state).ensure_dirs()
    assert sync.rebuild(config).outcome == "succeeded"

    with read_snapshot(config.local.db_path) as (conn, meta):
        repo_root = conn.execute(
            "SELECT source_root_id FROM documents WHERE source_root_id LIKE 'superpowers_docs:repo:%'"
        ).fetchone()[0]
        getter = Getter(config, config.local.db_path, conn, meta, clock)

        err = _code(lambda: getter.run("a-copy", "plan.md", scope="all", mode="manual"))
        assert err.code == NOT_REPRESENTATIVE
        assert f"{repo_root}:docs/superpowers/plans/plan.md" in err.message

        fresh_resp = getter.run(repo_root, "docs/superpowers/plans/plan.md", scope="all", mode="manual")
        assert fresh_resp.document.duplicate_count == 2
        assert fresh_resp.segments

        assert _code(lambda: _run_stale(getter, repo_root, "docs/superpowers/plans/plan.md", scope="all", mode="auto")).code == NOT_FOUND
        stale_manual = _run_stale(getter, repo_root, "docs/superpowers/plans/plan.md", scope="all", mode="manual")
        assert stale_manual.freshness.stale is True
        assert stale_manual.document.duplicate_count == 2
        assert stale_manual.segments


def _reference_full_table_run_get(
    conn: sqlite3.Connection,
    source_root_id: str,
    relative_path: str,
    line_range: tuple[int, int] | None,
    max_chars: int,
    *,
    project_context: ProjectContext,
    scope: str,
    mode: str,
    freshness: Freshness,
    canonical_root_ids: frozenset[str],
) -> GetResponse:
    """Fixed pre-M3 two-pass full-table reference oracle for run_get."""
    _validate_scope_mode(scope, mode)
    if not _is_int(max_chars) or not 1 <= max_chars <= MAX_GET_CHARS:
        raise QueryError(INVALID_ARGUMENTS, f"max_chars must be between 1 and {MAX_GET_CHARS}")
    if line_range is not None:
        if (
            not isinstance(line_range, (tuple, list))
            or len(line_range) != 2
            or not all(_is_int(n) for n in line_range)
            or not 1 <= line_range[0] <= line_range[1]
        ):
            raise QueryError(INVALID_ARGUMENTS, "line_range must be two integers with 1 <= start <= end")
        line_range = (line_range[0], line_range[1])

    cte, params = _rep_cte(
        scope=scope,
        mode=mode,
        source_kinds=None,
        project_ids=project_context.project_ids,
        canonical_root_ids=canonical_root_ids,
        content_group_id=None,
    )
    rows = _fetch(
        conn,
        f"{cte} SELECT * FROM rep WHERE source_root_id = ? AND relative_path = ?",
        [*params, source_root_id, relative_path],
    )
    if not rows:
        raise QueryError(NOT_FOUND, "document not found")
    row = rows[0]
    if row["rn"] != 1:
        rep = _fetch(
            conn,
            f"{cte} SELECT source_root_id, relative_path FROM rep WHERE content_group_id = ? AND rn = 1",
            [*params, row["content_group_id"]],
        )[0]
        raise QueryError(
            NOT_REPRESENTATIVE,
            f"document is not the representative of its content group; use {rep['source_root_id']}:{rep['relative_path']}",
        )

    segments = [] if mode == "auto" and freshness.stale else document_segments(conn, source_root_id, relative_path)
    if line_range is not None:
        a, b = line_range
        segments = [g for g in segments if g.start_line <= b and g.end_line >= a]
    out = []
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
        conn,
        row,
        score=0.0,
        score_breakdown={},
        snippet="",
        heading_path=[],
        start_line=covered[0] if covered else 0,
        end_line=covered[1] if covered else 0,
    )
    return GetResponse(document, out, line_range, covered, truncated, freshness, project_context, scope)


def _assert_run_get_matches_reference(
    conn: sqlite3.Connection,
    *,
    targets: list[tuple[str, str]],
    scopes: tuple[str, ...],
    modes: tuple[str, ...],
    freshnesses: list[Freshness],
    contexts: list[ProjectContext],
    canonical_sets: list[frozenset[str]],
    ranges_and_limits: list[tuple[tuple[int, int] | None, int]],
) -> dict[str, int]:
    counts = {"ok": 0, NOT_REPRESENTATIVE: 0, NOT_FOUND: 0}
    for source_root_id, relative_path in targets:
        for scope in scopes:
            for mode in modes:
                for freshness in freshnesses:
                    for ctx in contexts:
                        for canonical_root_ids in canonical_sets:
                            for line_range, max_chars in ranges_and_limits:
                                actual_err: QueryError | None = None
                                ref_err: QueryError | None = None
                                actual_resp: GetResponse | None = None
                                ref_resp: GetResponse | None = None
                                try:
                                    actual_resp = run_get(
                                        conn,
                                        source_root_id,
                                        relative_path,
                                        line_range,
                                        max_chars,
                                        project_context=ctx,
                                        scope=scope,
                                        mode=mode,
                                        freshness=freshness,
                                        canonical_root_ids=canonical_root_ids,
                                    )
                                except QueryError as exc:
                                    actual_err = exc
                                try:
                                    ref_resp = _reference_full_table_run_get(
                                        conn,
                                        source_root_id,
                                        relative_path,
                                        line_range,
                                        max_chars,
                                        project_context=ctx,
                                        scope=scope,
                                        mode=mode,
                                        freshness=freshness,
                                        canonical_root_ids=canonical_root_ids,
                                    )
                                except QueryError as exc:
                                    ref_err = exc

                                if ref_err is not None:
                                    assert actual_err is not None, (
                                        f"expected QueryError {ref_err.code!r} for {(source_root_id, relative_path)} "
                                        f"scope={scope} mode={mode} stale={freshness.stale} ctx={ctx.project_ids}"
                                    )
                                    assert (actual_err.code, actual_err.message) == (ref_err.code, ref_err.message)
                                    counts[ref_err.code] += 1
                                else:
                                    assert actual_err is None and actual_resp is not None and ref_resp is not None
                                    assert actual_resp.document == ref_resp.document
                                    assert actual_resp.document.duplicate_count == ref_resp.document.duplicate_count
                                    assert actual_resp.segments == ref_resp.segments
                                    assert actual_resp.covered_range == ref_resp.covered_range
                                    assert actual_resp.requested_range == ref_resp.requested_range
                                    assert actual_resp.truncated == ref_resp.truncated
                                    assert actual_resp.freshness == ref_resp.freshness
                                    assert actual_resp.project_context == ref_resp.project_context
                                    assert actual_resp.scope == ref_resp.scope
                                    assert actual_resp == ref_resp
                                    counts["ok"] += 1
    return counts


def test_run_get_in_memory_cross_matrix_matches_full_table_reference_oracle():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    try:
        conn.execute("BEGIN")
        create_schema(conn)
        now_iso = "2026-10-08T00:00:00+00:00"
        conn.execute(
            "UPDATE meta SET index_generation = 1, last_clean_generation = 1, "
            "last_reconcile_completed_at = ?, last_reconcile_status = 'succeeded'",
            (now_iso,),
        )

        roots = [
            ("global-root", "approved_memory"),
            ("proj-root", "claude_auto_memory"),
            ("z-canon-root", "claude_auto_memory"),
            ("a-mirror-root", "claude_auto_memory"),
            ("superpowers_docs:repo:repo-main", "superpowers_docs"),
            ("superpowers_docs:repo:repo-stale", "superpowers_docs"),
            ("a-static-twin", "superpowers_docs"),
            ("z-approved-root", "approved_memory"),
            ("a-artifact-root", "artifact"),
            ("a-manual-copy", "review_memory"),
            ("z-auto-copy", "approved_memory"),
        ]
        conn.executemany(
            "INSERT INTO source_roots (source_root_id, kind, last_enum_status, last_enum_at) VALUES (?, ?, 'ok', ?)",
            [(rid, kind, now_iso) for rid, kind in roots],
        )
        conn.executemany(
            "INSERT INTO repos (repo_identity, common_dir, scan_root_id, main_checkout_relative, status, first_seen, last_seen) "
            "VALUES (?, ?, 'scan', ?, ?, ?, ?)",
            [
                ("repo-main", "/Users/example/repos/main/.git", "main", "ok", now_iso, now_iso),
                ("repo-stale", "/Users/example/repos/stale/.git", "scan-stale", "missing", now_iso, now_iso),
            ],
        )

        synthetic_docs = [
            ("global-root", "global-auto-body.md", "approved_memory", "grp-global-auto-body", None, "approved", "global", "auto-body"),
            ("global-root", "global-auto-hint.md", "approved_memory", "grp-global-auto-hint", None, "auto-memory", "global", "auto-hint"),
            ("global-root", "global-manual.md", "approved_memory", "grp-global-manual", None, "auto-memory", "global", "manual-only"),
            ("global-root", "global-excluded.md", "approved_memory", "grp-global-excluded", None, "approved", "global", "excluded"),
            ("proj-root", "alpha-only.md", "claude_auto_memory", "grp-alpha-only", "proj-alpha", "auto-memory", "project", "auto-body"),
            ("proj-root", "beta-only.md", "claude_auto_memory", "grp-beta-only", "proj-beta", "auto-memory", "project", "auto-body"),
            ("z-canon-root", "canon-doc.md", "claude_auto_memory", "grp-canon", None, "auto-memory", "global", "auto-body"),
            ("a-mirror-root", "canon-doc.md", "claude_auto_memory", "grp-canon", None, "auto-memory", "global", "auto-body"),
            ("superpowers_docs:repo:repo-main", "plan.md", "superpowers_docs", "grp-main-checkout", None, "artifact", "global", "auto-body"),
            ("superpowers_docs:repo:repo-stale", "plan.md", "superpowers_docs", "grp-main-checkout", None, "artifact", "global", "auto-body"),
            ("a-static-twin", "plan.md", "superpowers_docs", "grp-main-checkout", None, "artifact", "global", "auto-body"),
            ("z-approved-root", "b.md", "approved_memory", "grp-auth-tie", None, "approved", "global", "auto-body"),
            ("z-approved-root", "a.md", "approved_memory", "grp-auth-tie", None, "approved", "global", "auto-body"),
            ("a-artifact-root", "a.md", "artifact", "grp-auth-tie", None, "artifact", "global", "auto-body"),
            ("proj-root", "shared-alpha.md", "claude_auto_memory", "grp-cross-project", "proj-alpha", "auto-memory", "project", "auto-body"),
            ("proj-root", "shared-beta.md", "claude_auto_memory", "grp-cross-project", "proj-beta", "auto-memory", "project", "auto-body"),
            ("a-manual-copy", "mixed.md", "review_memory", "grp-mixed-policy", None, "approved", "global", "manual-only"),
            ("z-auto-copy", "mixed.md", "approved_memory", "grp-mixed-policy", None, "auto-memory", "global", "auto-body"),
        ]
        for root_id, rel, kind, gid, pid, auth, doc_scope, policy in synthetic_docs:
            canon_path = f"/Users/example/docs/{root_id}/{rel}"
            basis = json.dumps({"authority": "adapter_rule", "scope": "adapter_rule", "retrieval_policy": "adapter_rule"})
            conn.execute(
                "INSERT INTO documents (source_root_id, relative_path, canonical_path, source_kind, size, mtime_ns, "
                "content_hash, ingest_fingerprint, content_group_id, project_id, ownership_status, ownership_evidence, "
                "authority, lifecycle, scope, configured_retrieval_policy, effective_retrieval_policy, metadata_basis, "
                "memory_type, doc_timestamp, doc_timestamp_source, title, summary, indexed_at) "
                "VALUES (?, ?, ?, ?, 128, 1000, ?, ?, ?, ?, ?, NULL, ?, 'active', ?, ?, ?, ?, NULL, ?, 'mtime', ?, ?, ?)",
                (
                    root_id,
                    rel,
                    canon_path,
                    kind,
                    f"hash-{gid}",
                    f"fp-{root_id}-{rel}",
                    gid,
                    pid,
                    "resolved" if pid else "global",
                    auth,
                    doc_scope,
                    policy,
                    policy,
                    basis,
                    now_iso,
                    f"Title {rel}",
                    f"Summary for {gid}",
                    now_iso,
                ),
            )
            conn.executemany(
                "INSERT INTO chunks (source_root_id, relative_path, ordinal, heading_path, text, start_line, end_line) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (root_id, rel, 0, json.dumps(["Overview"]), f"line 1 of {rel}\nline 2 of {rel}\n", 1, 2),
                    (root_id, rel, 1, json.dumps(["Overview", "Details"]), f"line 3 of {rel}\nline 4 of {rel}\n", 3, 4),
                ],
            )

        conn.execute(
            "INSERT INTO policy_adjustments (source_root_id, relative_path, rule_id, reason, evidence, before, after) "
            "VALUES ('global-root', 'global-excluded.md', 'override', 'explicit override', '{\"source\": \"test\"}', 'auto-body', 'excluded')"
        )
        conn.execute(
            "INSERT INTO derived_signals (source_root_id, relative_path, signal, value, rule_version, evidence, effect) "
            "VALUES ('global-root', 'global-auto-body.md', 'pinned', 'true', 'v1', '{\"origin\": \"test\"}', 'rank')"
        )
        conn.execute("COMMIT")

        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")

        targets = [(root_id, rel) for root_id, rel, *_ in synthetic_docs] + [
            ("global-root", "does-not-exist.md"),
            ("missing-root", "nope.md"),
        ]
        freshnesses = [
            Freshness("clean", None, 1, 1, now_iso, 0, False),
            Freshness("requested", None, 1, 0, None, 1, True),
        ]
        contexts = [
            ProjectContext.NONE,
            ProjectContext("project", frozenset({"proj-alpha"}), True),
            ProjectContext("project", frozenset({"proj-beta"}), True),
            ProjectContext("project", frozenset({"proj-alpha", "proj-beta"}), True),
        ]
        canonical_sets = [
            frozenset(),
            frozenset({"z-canon-root"}),
        ]
        ranges_and_limits = [
            (None, 20_000),
            ((1, 3), 24),
        ]

        counts = _assert_run_get_matches_reference(
            conn,
            targets=targets,
            scopes=("default", "all"),
            modes=("auto", "manual"),
            freshnesses=freshnesses,
            contexts=contexts,
            canonical_sets=canonical_sets,
            ranges_and_limits=ranges_and_limits,
        )
        assert sum(counts.values()) == len(targets) * 2 * 2 * 2 * 4 * 2 * 2
        assert sum(counts.values()) >= 500
        assert counts["ok"] > 0
        assert counts[NOT_REPRESENTATIVE] > 0
        assert counts[NOT_FOUND] > 0
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.close()


def test_run_get_writer_indexed_cross_matrix_matches_full_table_reference_oracle(tmp_path, clock, gitutil):
    config, project_ids, alpha_slug, beta_slug = _build_multi_group_index(tmp_path, gitutil)
    alpha_shared_rel = f"{alpha_slug}/memory/shared-group.md"
    beta_shared_rel = f"{beta_slug}/memory/shared-group.md"
    beta_only_rel = f"{beta_slug}/memory/beta-only.md"
    alpha_unrelated_rel = f"{alpha_slug}/memory/alpha-unrelated-0.md"

    targets = [
        ("approved-memory", "unrelated-00.md"),
        ("approved-memory", "excluded-note.md"),
        ("review-memory", "manual-only.md"),
        ("a-auto-plain", alpha_unrelated_rel),
        ("z-auto-canon", alpha_shared_rel),
        ("a-auto-plain", alpha_shared_rel),
        ("a-auto-plain", beta_shared_rel),
        ("a-auto-plain", beta_only_rel),
        ("approved-memory", "does-not-exist.md"),
    ]
    contexts = [
        ProjectContext.NONE,
        ProjectContext("project", frozenset({project_ids["alpha"]}), True),
        ProjectContext("project", frozenset({project_ids["beta"]}), True),
        ProjectContext("project", frozenset({project_ids["alpha"], project_ids["beta"]}), True),
    ]
    config_canonical = frozenset(r.source_root_id for r in config.local.roots if r.canonical)
    canonical_sets = [frozenset(), config_canonical]
    ranges_and_limits = [(None, 20_000), ((1, 10), 30)]

    with read_snapshot(config.local.db_path) as (conn, meta):
        base_freshness = observe_freshness(config, StateLayout(config.local.state_dir), meta, clock=clock)
        freshnesses = [
            base_freshness,
            dataclasses.replace(base_freshness, observed_state="requested", stale=True),
        ]
        counts = _assert_run_get_matches_reference(
            conn,
            targets=targets,
            scopes=("default", "all"),
            modes=("auto", "manual"),
            freshnesses=freshnesses,
            contexts=contexts,
            canonical_sets=canonical_sets,
            ranges_and_limits=ranges_and_limits,
        )
        assert sum(counts.values()) == len(targets) * 2 * 2 * 2 * 4 * 2 * 2
        assert counts["ok"] > 0
        assert counts[NOT_REPRESENTATIVE] > 0
        assert counts[NOT_FOUND] > 0
