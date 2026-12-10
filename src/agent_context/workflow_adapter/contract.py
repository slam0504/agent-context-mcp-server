"""Frozen contract constants for the Teamwork workflow adapter.

This module uses Python stdlib only and must never import any other
``agent_context`` module so callers and subprocess probes can load it without
pulling in query, store, pipeline, hook, or MCP dependencies.
"""
from __future__ import annotations

from types import MappingProxyType

# Teamwork roles and the subset restricted to read-only agent-context access.
ROLES: tuple[str, ...] = ("explorer", "planner", "builder", "auditor", "sentinel")
READONLY_ROLES: tuple[str, ...] = ("explorer", "planner", "builder", "auditor")

# Process exit codes shared by workflow adapter CLI / verification helpers.
EXIT_OK: int = 0
EXIT_VERIFICATION_FAILED: int = 1  # builder/auditor found failed citation(s)
EXIT_RESOURCE_UNAVAILABLE: int = 2  # INDEX_UNAVAILABLE, DEADLINE_EXCEEDED, SOURCE_UNAVAILABLE
EXIT_PARSE_ERROR: int = 3  # CORPUS_PARSE_ERROR
EXIT_CONFIG_ERROR: int = 4  # CONFIG_ERROR
EXIT_USAGE_ERROR: int = 64  # USAGE_ERROR

EXIT_CODES: frozenset[int] = frozenset(
    {
        EXIT_OK,
        EXIT_VERIFICATION_FAILED,
        EXIT_RESOURCE_UNAVAILABLE,
        EXIT_PARSE_ERROR,
        EXIT_CONFIG_ERROR,
        EXIT_USAGE_ERROR,
    }
)

# Structured workflow adapter error codes and their mapped process exit codes.
ERROR_CODES: tuple[str, ...] = (
    "DOC_NOT_FOUND",
    "DOC_SUPERSEDED",
    "DOC_NOT_REPRESENTATIVE",
    "INDEX_UNAVAILABLE",
    "DEADLINE_EXCEEDED",
    "SOURCE_UNAVAILABLE",
    "CORPUS_PARSE_ERROR",
    "CONFIG_ERROR",
    "USAGE_ERROR",
)

ERROR_CODE_TO_EXIT: MappingProxyType[str, int] = MappingProxyType(
    {
        "DOC_NOT_FOUND": EXIT_VERIFICATION_FAILED,
        "DOC_SUPERSEDED": EXIT_VERIFICATION_FAILED,
        "DOC_NOT_REPRESENTATIVE": EXIT_VERIFICATION_FAILED,
        "INDEX_UNAVAILABLE": EXIT_RESOURCE_UNAVAILABLE,
        "DEADLINE_EXCEEDED": EXIT_RESOURCE_UNAVAILABLE,
        "SOURCE_UNAVAILABLE": EXIT_RESOURCE_UNAVAILABLE,
        "CORPUS_PARSE_ERROR": EXIT_PARSE_ERROR,
        "CONFIG_ERROR": EXIT_CONFIG_ERROR,
        "USAGE_ERROR": EXIT_USAGE_ERROR,
    }
)

# Environment variables and corresponding roles.conf configuration keys.
ENV_VARS: tuple[str, ...] = (
    "WORKFLOW_AC_ROOT",
    "WORKFLOW_AC_PYTHON",
    "WORKFLOW_AC_CONFIG_DIR",
    "WORKFLOW_AC_LOCAL_CONFIG",
)

ROLES_CONF_KEYS: tuple[str, ...] = (
    "ac_root",
    "ac_python",
    "ac_config_dir",
    "ac_local_config",
)

ENV_VAR_TO_ROLES_CONF_KEY: MappingProxyType[str, str] = MappingProxyType(
    {
        "WORKFLOW_AC_ROOT": "ac_root",
        "WORKFLOW_AC_PYTHON": "ac_python",
        "WORKFLOW_AC_CONFIG_DIR": "ac_config_dir",
        "WORKFLOW_AC_LOCAL_CONFIG": "ac_local_config",
    }
)

ROLES_CONF_KEY_TO_ENV_VAR: MappingProxyType[str, str] = MappingProxyType(
    {conf_key: env_var for env_var, conf_key in ENV_VAR_TO_ROLES_CONF_KEY.items()}
)

# Public hit and freshness payload fields mirrored from mcp_server (never includes canonical_path).
HIT_FIELDS: tuple[str, ...] = (
    "source_root_id",
    "relative_path",
    "source_kind",
    "authority",
    "lifecycle",
    "scope",
    "project_id",
    "ownership_status",
    "configured_retrieval_policy",
    "effective_retrieval_policy",
    "metadata_basis",
    "policy_adjustments",
    "derived_signals",
    "content_group_id",
    "duplicate_count",
    "score",
    "score_breakdown",
    "snippet",
    "heading_path",
    "start_line",
    "end_line",
)

FRESHNESS_FIELDS: tuple[str, ...] = (
    "observed_state",
    "reason",
    "index_generation",
    "last_clean_generation",
    "last_reconcile_completed_at",
    "pending_work",
    "stale",
)

# Planner constraint & exclusion contract values (aligned with metadata.enums).
PLANNER_EXCLUDE_REASONS: tuple[str, ...] = (
    "superseded",
    "not_approved",
    "lifecycle_inactive",
    "policy_excluded",
)
PLANNER_CONSTRAINT_AUTHORITY: str = "approved"
PLANNER_CONSTRAINT_LIFECYCLE: str = "active"
PLANNER_EXCLUDED_POLICY: str = "excluded"

# Auditor citation prefix for `[ac:SRC_ID/REL_PATH]` references.
AUDITOR_CITATION_PREFIX: str = "ac"

# Modules that workflow read-only paths and adapters must never import.
FORBIDDEN_WORKFLOW_MODULES: tuple[str, ...] = (
    "agent_context.store.sync",
    "agent_context.store.writer",
    "agent_context.pipeline",
    "agent_context.adapters",
    "agent_context.runtime.coordinator",
    "agent_context.inventory",
    "agent_context.hooks",
    "mcp",
)
