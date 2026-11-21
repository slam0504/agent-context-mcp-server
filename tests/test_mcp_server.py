"""The MCP server end to end: a real `python -m agent_context.cli mcp` subprocess driven by the
SDK's stdio client. This proves the protocol integration with the SDK client, not a real host.
Everything lives under tmp_path; the index comes from the real writer (indexed_project)."""
from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from mcp.client import Client  # noqa: E402
from mcp.client.stdio import StdioServerParameters  # noqa: E402

from agent_context.ownership.slug import claude_slug  # noqa: E402
from agent_context.store import schema  # noqa: E402
from tests.query.conftest import SHIPPED_CONFIG, IndexedProject, indexed_project  # noqa: E402,F401  (fixture reused)

SRC = str(Path(__file__).resolve().parent.parent / "src")
TIMEOUT = 60.0


@pytest.fixture
def server(indexed_project: IndexedProject, tmp_path: Path) -> StdioServerParameters:
    shutil.copy(SHIPPED_CONFIG / "ranker.yaml", indexed_project.config_dir / "ranker.yaml")
    return StdioServerParameters(
        command=sys.executable,
        args=[
            "-m", "agent_context.cli", "mcp",
            "--config-dir", str(indexed_project.config_dir), "--local-config", str(indexed_project.local_config),
        ],
        env={"PYTHONPATH": SRC},
        cwd=tmp_path,  # D2: the server's own cwd is never a project source
    )


def _session(params: StdioServerParameters, steps):
    """Run steps(client) against one server process, bounded so a hung server cannot hang the suite."""

    async def main():
        async with Client(params) as client:
            return await steps(client)

    return asyncio.run(asyncio.wait_for(main(), TIMEOUT))


def _decode(result) -> dict:
    assert len(result.content) == 1
    return json.loads(result.content[0].text)


def _call(params, tool: str, arguments: dict):
    async def steps(client):
        return await client.call_tool(tool, arguments)

    result = _session(params, steps)
    return result, _decode(result)


def _keys(payload: dict) -> set[str]:
    return {f"{r['source_root_id']}/{r['relative_path']}" for r in payload["results"]}


def test_lists_exactly_two_tools(server):
    async def steps(client):
        return (await client.list_tools()).tools

    tools = _session(server, steps)
    assert sorted(t.name for t in tools) == ["get_context", "search_context"]
    get_tool = next(t for t in tools if t.name == "get_context")
    assert "covered_range" in get_tool.description and "empty" in get_tool.description
    search_tool = next(t for t in tools if t.name == "search_context")
    assert search_tool.input_schema["properties"]["limit"]["default"] == 10


def test_search_context_with_cwd_returns_project_and_global(server, indexed_project):
    alpha = indexed_project.repo_dirs["alpha"]
    result, payload = _call(server, "search_context", {"query": "rollout", "cwd": str(alpha), "scope": "default"})
    assert not result.is_error
    assert payload["project_context"]["source"] == "cwd"
    assert indexed_project.project_ids["alpha"] in payload["project_context"]["project_ids"]
    assert payload["project_context"]["trusted"] is True
    _, global_payload = _call(server, "search_context", {"query": "Always prefer small reviewable commits", "cwd": str(alpha)})
    assert "approved-memory/global-style.md" in _keys(global_payload)
    assert any("alpha-hint.md" in k for k in _keys(payload))
    assert not any("beta-hint.md" in k for k in _keys(payload))
    assert {"source", "project_ids", "trusted"} == set(payload["project_context"])
    assert set(payload["freshness"]) == {
        "observed_state", "reason", "index_generation", "last_clean_generation",
        "last_reconcile_completed_at", "pending_work", "stale",
    }
    assert {"scope", "ranker_version", "like_truncated", "broader_scope_matches"} <= set(payload)


def test_search_context_without_cwd_or_project_is_global_only(server):
    result, payload = _call(server, "search_context", {"query": "rollout"})
    assert not result.is_error
    assert payload["project_context"] == {"source": "none", "project_ids": [], "trusted": False}
    assert not any("hint" in k for k in _keys(payload))
    _, global_payload = _call(server, "search_context", {"query": "Always prefer small reviewable commits"})
    assert "approved-memory/global-style.md" in _keys(global_payload)


def test_cwd_and_project_together_is_tool_error(server, indexed_project):
    alpha = str(indexed_project.repo_dirs["alpha"])
    for tool, extra in (
        ("search_context", {"query": "rollout"}),
        ("get_context", {"source_root_id": "approved-memory", "relative_path": "global-style.md"}),
    ):
        result, payload = _call(server, tool, {**extra, "cwd": alpha, "project": "x"})
        assert result.is_error is True
        assert payload["error"]["code"] == "conflicting_project_arguments"
        assert set(payload) == {"error"}


def test_response_contains_no_absolute_path(server, indexed_project, tmp_path):
    alpha = str(indexed_project.repo_dirs["alpha"])
    _, found = _call(server, "search_context", {"query": "rollout", "cwd": alpha, "scope": "all"})
    assert found["results"]
    rel = next(r for r in found["results"] if "alpha-hint.md" in r["relative_path"])
    _, got = _call(server, "get_context", {
        "source_root_id": rel["source_root_id"], "relative_path": rel["relative_path"], "cwd": alpha,
    })
    assert got["segments"]
    result, missing = _call(server, "get_context", {"source_root_id": "approved-memory", "relative_path": "nope.md"})
    assert result.is_error is True and missing["error"]["code"] == "not_found"
    for payload in (found, got, missing):
        text = json.dumps(payload)
        assert str(tmp_path) not in text
        assert str(tmp_path.resolve()) not in text
        assert "canonical_path" not in text and "ownership_evidence" not in text


def test_get_context_returns_segments_and_ranges(server):
    _, payload = _call(server, "get_context", {"source_root_id": "approved-memory", "relative_path": "global-style.md"})
    assert payload["document"]["relative_path"] == "global-style.md"
    assert "small reviewable commits" in payload["segments"][0]["text"]
    assert payload["truncated"] is False and payload["requested_range"] is None
    assert payload["covered_range"] is not None
    _, empty = _call(server, "get_context", {
        "source_root_id": "approved-memory", "relative_path": "global-style.md", "start_line": 500, "end_line": 600,
    })
    assert empty["segments"] == [] and empty["covered_range"] is None
    assert empty["requested_range"] == [500, 600]
    assert (empty["document"]["start_line"], empty["document"]["end_line"]) == (0, 0)


def test_get_context_rejects_half_open_range(server):
    result, payload = _call(server, "get_context", {
        "source_root_id": "approved-memory", "relative_path": "global-style.md", "start_line": 3,
    })
    assert result.is_error and payload["error"]["code"] == "invalid_arguments"


def test_limit_over_max_is_invalid_arguments(server):
    result, payload = _call(server, "search_context", {"query": "rollout", "limit": 21})
    assert result.is_error and payload["error"]["code"] == "invalid_arguments"
    result, payload = _call(server, "search_context", {"query": "commits", "limit": 20})
    assert not result.is_error


def test_get_context_cannot_bypass_scope_with_known_ids(server, indexed_project):
    alpha = str(indexed_project.repo_dirs["alpha"])
    beta_rel = f"{claude_slug(indexed_project.repo_dirs['beta'].resolve())}/memory/beta-hint.md"
    args = {"source_root_id": "claude-auto-memory", "relative_path": beta_rel}
    for extra in ({"cwd": alpha}, {}, {"project": indexed_project.project_ids["alpha"]}):
        result, payload = _call(server, "get_context", {**args, **extra})
        assert result.is_error and payload["error"]["code"] == "not_found", extra
    # excluded stays hidden even with an explicit scope=all
    result, payload = _call(server, "get_context", {
        "source_root_id": "approved-memory", "relative_path": "excluded-note.md", "scope": "all",
    })
    assert result.is_error and payload["error"]["code"] == "not_found"
    # the explicit cross-project request is allowed
    result, payload = _call(server, "get_context", {**args, "scope": "all", "cwd": alpha})
    assert not result.is_error


def test_schema_upgrade_during_server_life_fails_next_call(server, indexed_project):
    async def steps(client):
        first = await client.call_tool("search_context", {"query": "commits"})
        conn = sqlite3.connect(indexed_project.db_path)
        conn.execute("UPDATE meta SET schema_version = ?", (schema.SCHEMA_VERSION + 1,))
        conn.commit()
        conn.close()
        second = await client.call_tool("search_context", {"query": "commits"})
        return first, second

    first, second = _session(server, steps)
    assert not first.is_error
    assert second.is_error is True
    error = _decode(second)["error"]
    assert error["code"] == "index_unavailable" and "schema_newer" in error["message"]
    assert str(indexed_project.db_path) not in json.dumps(error)


def test_missing_index_is_structured_error_not_traceback(server, indexed_project):
    indexed_project.db_path.unlink()
    result, payload = _call(server, "search_context", {"query": "commits"})
    assert result.is_error is True
    assert payload["error"]["code"] == "index_unavailable" and "no_index" in payload["error"]["message"]
    assert "Traceback" not in json.dumps(payload)
    result, payload = _call(server, "get_context", {"source_root_id": "approved-memory", "relative_path": "global-style.md"})
    assert result.is_error and payload["error"]["code"] == "index_unavailable"


def test_unresolvable_cwd_searches_global_only(server, tmp_path):
    async def steps(client):
        return [
            await client.call_tool("search_context", {"query": "rollout commits", "cwd": cwd})
            for cwd in ("relative/path", str(tmp_path / "does-not-exist"))
        ]

    for result in _session(server, steps):
        assert not result.is_error
        payload = _decode(result)
        assert payload["project_context"] == {"source": "cwd", "project_ids": [], "trusted": False}
        assert payload["results"]
        assert all(r["scope"] == "global" for r in payload["results"])
        assert not any("hint" in k for k in _keys(payload))


def test_get_context_hides_copies_and_missing_documents_alike(server, indexed_project):
    beta_rel = f"{claude_slug(indexed_project.repo_dirs['beta'].resolve())}/memory/beta-hint.md"

    async def steps(client):
        mirror = await client.call_tool("get_context", {"source_root_id": "a-mirror", "relative_path": "identical.md"})
        missing = await client.call_tool("get_context", {"source_root_id": "approved-memory", "relative_path": "nope.md"})
        out_of_scope = await client.call_tool(
            "get_context", {"source_root_id": "claude-auto-memory", "relative_path": beta_rel},
        )
        return mirror, missing, out_of_scope

    mirror, missing, out_of_scope = _session(server, steps)
    for result in (mirror, missing, out_of_scope):
        assert result.is_error is True
        assert set(_decode(result)) == {"error"}  # no document or segments
    assert _decode(mirror)["error"]["code"] == "not_representative"
    assert "approved-memory:identical.md" in _decode(mirror)["error"]["message"]
    assert _decode(missing)["error"]["code"] == "not_found"
    assert _decode(missing)["error"] == _decode(out_of_scope)["error"]  # same code and message: no existence leak


def test_mcp_search_response_keys_are_unchanged(server):
    """Plan 4 D8: SearchResult gained hint fields, but the MCP result allowlist must not."""
    from agent_context.mcp_server import _RESULT_FIELDS

    _, payload = _call(server, "search_context", {"query": "small reviewable commits", "scope": "all"})
    assert payload["results"]
    for result in payload["results"]:
        assert set(result) == set(_RESULT_FIELDS)
