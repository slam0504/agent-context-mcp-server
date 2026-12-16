"""Read-only query library over the agent-context index (Plan 3)."""
from agent_context.query.engine import (
    GetResponse,
    QueryStatus,
    SearchFilters,
    SearchResponse,
    SearchResult,
    Segment,
    get,
    search,
)
from agent_context.query.integrity import IngestIntegrity
from agent_context.query.parser import (
    MAX_COVERAGE_GRAMS,
    MAX_FRAGMENTS,
    MAX_QUERY_CHARS,
    PARSER_VERSION,
    Fragment,
    ParsedQuery,
    parse_query,
)

__all__ = [
    "MAX_COVERAGE_GRAMS",
    "MAX_FRAGMENTS",
    "MAX_QUERY_CHARS",
    "PARSER_VERSION",
    "Fragment",
    "GetResponse",
    "IngestIntegrity",
    "QueryStatus",
    "SearchFilters",
    "SearchResponse",
    "SearchResult",
    "Segment",
    "ParsedQuery",
    "get",
    "parse_query",
    "search",
]
