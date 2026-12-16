"""stdio MCP server exposing the read-only query library as `search_context` / `get_context`
(spec 7.5). The only module allowed to import `mcp` (spec 4.4); cli.py imports it lazily.

Configuration is loaded once by the caller. Every tool call goes through query.search / query.get,
which open a fresh read-only snapshot per call (D4): no connection is cached here, so a schema
change during the server's life fails the next call instead of serving stale state.
Responses are built from an explicit allowlist and never contain an absolute path.
"""
from __future__ import annotations

import dataclasses
import json
import os
import sys
import threading
import traceback
from collections.abc import Callable
from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import CallToolResult, TextContent

from agent_context.config.models import AppConfig
from agent_context.query import SearchFilters, get, search
from agent_context.query.context import ProjectContext, resolve_project_context
from agent_context.query.errors import INVALID_ARGUMENTS, QueryError
from agent_context.query.ranker import RankerConfig
from agent_context.runtime.statefiles import Clock, StateLayout

# Every SearchResult field except canonical_path (absolute). Anything new on SearchResult stays
# out of MCP responses until it is added here on purpose.
_RESULT_FIELDS = (
    "source_root_id", "relative_path", "source_kind", "authority", "lifecycle", "scope", "project_id",
    "ownership_status", "configured_retrieval_policy", "effective_retrieval_policy", "metadata_basis",
    "policy_adjustments", "derived_signals", "content_group_id", "duplicate_count", "score",
    "score_breakdown", "snippet", "heading_path", "start_line", "end_line",
)
_FRESHNESS_FIELDS = (
    "observed_state", "reason", "index_generation", "last_clean_generation",
    "last_reconcile_completed_at", "pending_work", "stale",
)
_SEGMENT_FIELDS = ("ordinal", "start_line", "end_line", "heading_path", "text")


def _neither_clause(verb: str, trusting: bool) -> str:
    """What a call with neither cwd nor project gets; it depends on --trust-process-cwd-for (D20)."""
    if not trusting:
        return f"with neither, only global documents are {verb}."
    return (
        "with neither, the server's process cwd is used only when the calling client's name and version "
        "exactly match an entry the operator listed with --trust-process-cwd-for, and otherwise only global "
        f"documents are {verb}; an explicit cwd or project always takes precedence over the process cwd."
    )


def _search_description(trusting: bool) -> str:
    return (
        "Search the agent-context index (manual mode). Pass cwd (absolute path) or project, not both; "
        f"{_neither_clause('searched', trusting)} scope=default is the project plus global, "
        "scope=all must be explicit. limit is 1-20 (default 10); larger values are rejected. "
        "Responses include project_context (source, project_ids, trusted), query_status, and "
        "visible-scope ingest_integrity; pass compact=True to omit score_breakdown only. "
        "Recommended protocol: search with limit=5 first, then read candidate hits via get_context "
        "with the same cwd or project and explicit start_line and end_line."
    )


def _get_description(trusting: bool) -> str:
    return (
        "Read the indexed segments of one document by source_root_id and relative_path (manual mode; "
        "same scope and access rules as search_context). Pass cwd (absolute path) or project, not both; "
        f"{_neither_clause('readable', trusting)} Segments are indexed content, not the original file. "
        "Give both start_line and end_line to keep only segments overlapping that range. "
        "`segments` can be empty (for example no segment overlaps the requested range); then `covered_range` "
        "is null and the document's start_line/end_line are 0/0. "
        "Check freshness.stale, truncated, empty segments, and freshness.index_generation: re-verify "
        "citations if index_generation changes, and expand surrounding lines or read the original file "
        "when truncated or checking rules, conflicts, or negations."
    )


# The fallback notice is written at most once per server process, whatever the reason and however many
# requests cause it. Sync tools run on worker threads, hence the lock.
_FALLBACK_NOTICE = (
    "agent-context: --trust-process-cwd-for is set, but a request with neither cwd nor project came from a "
    "client whose clientInfo is missing or not listed; such requests see global documents only "
    "(logged once per process)"
)
_fallback_lock = threading.Lock()
_fallback_logged = False


def _log_fallback_once() -> None:
    # Fixed text on purpose: nothing the client sent (name, version, title, ...) reaches the log.
    global _fallback_logged
    with _fallback_lock:
        if _fallback_logged:
            return
        _fallback_logged = True
    print(_FALLBACK_NOTICE, file=sys.stderr, flush=True)


def _process_cwd() -> str:
    try:
        return os.getcwd()
    except OSError:
        # The directory is gone: "" is not absolute, so it resolves to an untrusted process_cwd.
        return ""


def _pick(obj: object, names: tuple[str, ...]) -> dict[str, Any]:
    return {name: getattr(obj, name) for name in names}


def _result(result: object) -> dict[str, Any]:
    return _pick(result, _RESULT_FIELDS)


def _common(response: Any) -> dict[str, Any]:
    context = response.project_context
    return {
        "freshness": _pick(response.freshness, _FRESHNESS_FIELDS),
        "project_context": {
            "source": context.source, "project_ids": sorted(context.project_ids), "trusted": context.trusted,
        },
        "scope": response.scope,
    }


def search_payload(response: Any, *, compact: bool = False) -> dict[str, Any]:
    if not isinstance(compact, bool):
        raise QueryError(INVALID_ARGUMENTS, "compact must be a boolean")
    results = [_result(r) for r in response.results]
    if compact:
        results = [{k: v for k, v in item.items() if k != "score_breakdown"} for item in results]
    ingest_integrity = (
        dataclasses.asdict(response.ingest_integrity)
        if response.ingest_integrity is not None
        else {"incomplete": False, "count": 0, "by_kind": {}}
    )
    return {
        "results": results,
        **_common(response),
        "ranker_version": response.ranker_version,
        "like_truncated": response.like_truncated,
        "broader_scope_matches": response.broader_scope_matches,
        "query_status": response.query_status,
        "ingest_integrity": ingest_integrity,
    }


def get_payload(response: Any) -> dict[str, Any]:
    return {
        "document": _result(response.document),
        "segments": [_pick(s, _SEGMENT_FIELDS) for s in response.segments],
        "requested_range": response.requested_range,
        "covered_range": response.covered_range,
        "truncated": response.truncated,
        **_common(response),
    }


def _text(data: object, *, is_error: bool) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(data, ensure_ascii=False, separators=(",", ":")))],
        is_error=is_error,
    )


def _error(code: str, message: str) -> CallToolResult:
    return _text({"error": {"code": code, "message": message}}, is_error=True)


def _guarded(operation: Callable[[], dict[str, Any]]) -> CallToolResult:
    try:
        return _text(operation(), is_error=False)
    except QueryError as exc:
        return _error(exc.code, exc.message)
    except Exception:
        # The caller gets no detail (it could carry a path); the operator gets the traceback.
        traceback.print_exc(file=sys.stderr)
        return _error("internal_error", "internal error; see the server log")


def build_server(
    config: AppConfig,
    ranker: RankerConfig,
    *,
    clock: Clock,
    trust_process_cwd_for: frozenset[tuple[str, str]] = frozenset(),
) -> MCPServer:
    """`trust_process_cwd_for` holds the (clientInfo.name, clientInfo.version) pairs whose requests may
    use this process's cwd when they pass neither cwd nor project (D20). Empty: never (Plan 3 D3)."""
    layout = StateLayout.for_config(config)
    server = MCPServer("agent-context")
    trusting = bool(trust_process_cwd_for)

    def context_for(ctx: Context, cwd: str | None, project: str | None) -> ProjectContext:
        process_cwd = None
        if trusting and cwd is None and project is None:
            # Read from the request being served, every time: on the 2026-07-28 envelope each request
            # carries its own clientInfo, so nothing about an earlier request may be remembered here.
            params = ctx.session.client_params
            info = None if params is None else params.client_info
            # Exact, case-sensitive, untrimmed comparison of both parts.
            if info is not None and (info.name, info.version) in trust_process_cwd_for:
                process_cwd = _process_cwd()
            else:
                _log_fallback_once()
        return resolve_project_context(
            cwd=cwd, project=project, overrides=config.overrides, process_cwd=process_cwd,
        )

    @server.tool(name="search_context", description=_search_description(trusting))
    def search_context(
        ctx: Context,
        query: str,
        scope: Literal["default", "all"] = "default",
        cwd: str | None = None,
        project: str | None = None,
        source_kinds: list[str] | None = None,
        limit: int = 10,
        compact: bool = False,
    ) -> CallToolResult:
        def run() -> dict[str, Any]:
            context = context_for(ctx, cwd, project)
            filters = SearchFilters(frozenset(source_kinds) if source_kinds else None)
            response = search(
                query, context, scope, filters, limit, "manual",
                config=config, layout=layout, ranker=ranker, clock=clock,
            )
            return search_payload(response, compact=compact)

        return _guarded(run)

    @server.tool(name="get_context", description=_get_description(trusting))
    def get_context(
        ctx: Context,
        source_root_id: str,
        relative_path: str,
        start_line: int | None = None,
        end_line: int | None = None,
        max_chars: int = 20000,
        scope: Literal["default", "all"] = "default",
        cwd: str | None = None,
        project: str | None = None,
    ) -> CallToolResult:
        def run() -> dict[str, Any]:
            if (start_line is None) != (end_line is None):
                raise QueryError(INVALID_ARGUMENTS, "start_line and end_line must be given together")
            context = context_for(ctx, cwd, project)
            line_range = None if start_line is None else (start_line, end_line)
            response = get(
                source_root_id, relative_path, line_range, max_chars, context, scope, "manual",
                config=config, layout=layout, clock=clock,
            )
            return get_payload(response)

        return _guarded(run)

    return server
