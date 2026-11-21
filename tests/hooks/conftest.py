import pytest

from tests.runtime.conftest import project, make_project, child_env, repo_src  # noqa: F401  (fixture reused; child_env needs repo_src)


@pytest.fixture
def cfg():
    from agent_context.hooks.settings import HintConfig

    return HintConfig(
        hint_version="t", min_score=0.5, min_coverage=0.5, min_authority="auto-memory",
        excluded_lifecycles=frozenset({"superseded"}), max_gap_from_top=0.2, max_hints=3,
        max_total_chars=2000, max_excerpt_chars=40, max_summary_chars=30, min_prompt_chars=10, search_limit=20,
    )


@pytest.fixture
def make_result():
    from agent_context.query.engine import SearchResult

    def make(**overrides):
        base = dict(
            source_root_id="root", relative_path="docs/a.md", source_kind="repo", authority="approved",
            lifecycle="active", scope="project", project_id=None, ownership_status=None,
            configured_retrieval_policy="auto-body", effective_retrieval_policy="auto-body",
            metadata_basis=None, policy_adjustments=[], derived_signals=[], content_group_id="g",
            duplicate_count=1, score=1.0, score_breakdown={"coverage": {"normalized": 1.0}},
            snippet="snippet text", heading_path=[], start_line=1, end_line=2,
            canonical_path="/abs/secret/docs/a.md", title="Title", summary="Summary", content_hash="h",
            doc_timestamp=None, doc_timestamp_source=None,
        )
        return SearchResult(**(base | overrides))

    return make


from tests.query.conftest import indexed_project  # noqa: E402,F401  (fixture reused by the prompt tests)
