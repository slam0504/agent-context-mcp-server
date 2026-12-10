"""Pure read-only Teamwork workflow adapter core (explorer, planner, builder, auditor).

All operations go strictly through ``query.search`` and ``query.get`` (fresh read-only
SQLite snapshots). No writer locks, DB writes, state-dir mutations, requests, or markers
are created. All emitted payloads and stderr lines are masked to prevent absolute path
leaks and never include ``canonical_path``.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from agent_context.config.loader import ConfigError, load_config
from agent_context.config.models import AppConfig
from agent_context.query import SearchFilters, get, search
from agent_context.query.context import ProjectContext, resolve_project_context
from agent_context.query.errors import (
    CONFLICTING_PROJECT_ARGUMENTS,
    DEADLINE_EXCEEDED,
    INDEX_UNAVAILABLE,
    INVALID_ARGUMENTS,
    NOT_FOUND,
    NOT_REPRESENTATIVE,
    QueryError,
)
from agent_context.query.ranker import RankerConfig, load_ranker_config
from agent_context.runtime.statefiles import Clock, StateLayout
from agent_context.workflow_adapter.contract import (
    AUDITOR_CITATION_PREFIX,
    ERROR_CODE_TO_EXIT,
    EXIT_CONFIG_ERROR,
    EXIT_OK,
    EXIT_PARSE_ERROR,
    EXIT_RESOURCE_UNAVAILABLE,
    EXIT_USAGE_ERROR,
    EXIT_VERIFICATION_FAILED,
    FRESHNESS_FIELDS,
    HIT_FIELDS,
    PLANNER_CONSTRAINT_AUTHORITY,
    PLANNER_CONSTRAINT_LIFECYCLE,
    PLANNER_EXCLUDED_POLICY,
)

AdapterResult = tuple[int, dict[str, Any], str | None]

_BUILDER_GET_MAX_CHARS = 256
# Strictly requires `[ac:ID/PATH]` (non-empty ID, `/`, non-empty PATH, no whitespace or brackets).
_CITATION_RE = re.compile(rf"\[{re.escape(AUDITOR_CITATION_PREFIX)}:([^\s\[\]/]+/[^\s\[\]]+?)\]")

# Single-pass masking regex:
# - Group `url`: preserve http:// and https:// URLs untouched.
# - Group `qpath`: quoted absolute Unix paths or file: URIs (may contain arbitrary spaces/Unicode).
# - Group `colon_path`: unquoted absolute path or file: URI terminated by `:` (e.g. ConfigError
#   `<abs path>: failed to read ...`), allowing arbitrary spaces/words inside the path.
# - Group `furi` / `apath`: unquoted file: URI or absolute Unix path in free text (may contain
#   spaces inside directory segments before `/`, or up to delimiter `;`, `,`, quotes, brackets).
_SEG = r"[^\s'\"()\[\]{}<>,;:`/]+"
_DIR_WITH_SPACES = rf"{_SEG}(?: {_SEG})*(?=/)"
_FILE_WITH_SPACES = rf"{_SEG}(?: {_SEG})*\.[A-Za-z0-9]{{1,12}}(?=$|[\s'\"()\[\]{{}}<>,;:`])"
_LAST_SEG = rf"(?:{_FILE_WITH_SPACES}|{_SEG})"
_PATH_TAIL = rf"(?:{_DIR_WITH_SPACES}/)*{_LAST_SEG}/?"

_MASK_RE = re.compile(
    rf"(?P<url>https?://[^\s'\"()\[\]{{}}<>,;`]+)"
    rf"|(?P<qpath>(?P<q>['\"])(?:file:/+|/+)(?:[^'\"\r\n]+)(?P=q))"
    rf"|(?P<colon_path>(?<![A-Za-z0-9_.\-/])(?:file:/+|/+)[^:'\"\r\n;,()\[\]{{}}<>`]+(?=:))"
    rf"|(?P<furi>file:/+{_PATH_TAIL})"
    rf"|(?P<apath>(?<![A-Za-z0-9_.\-/])/+{_PATH_TAIL})"
)
_STANDALONE_PATH_RE = re.compile(r"^(?:file:/+|/+)[^'\"\r\n;,()\[\]{}<>`]+$")
_QUERY_ERROR_MAP: dict[str, str] = {
    INDEX_UNAVAILABLE: "INDEX_UNAVAILABLE",
    DEADLINE_EXCEEDED: "DEADLINE_EXCEEDED",
    CONFLICTING_PROJECT_ARGUMENTS: "USAGE_ERROR",
    INVALID_ARGUMENTS: "USAGE_ERROR",
}


class _UtcClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)


def _replace_match(match: re.Match[str]) -> str:
    if match.group("url") is not None:
        return match.group("url")
    if match.group("qpath") is not None:
        quote = match.group("q")
        return f"{quote}<path>{quote}"
    return "<path>"


def mask_paths(text: str, *, known_paths: Sequence[str | Path] = ()) -> str:
    """Replace absolute Unix paths and file: URIs in ``text`` with ``<path>``."""
    if not text:
        return text
    cleaned = " ".join(text.splitlines()).strip()
    # 1. Exact scrubbing of caller-known paths (handles arbitrary spaces, stop-words, Unicode).
    raw_known: list[str] = []
    for item in known_paths:
        s = str(item)
        if s:
            raw_known.append(s)
    for kp in sorted(set(raw_known), key=len, reverse=True):
        if kp in cleaned:
            cleaned = cleaned.replace(kp, "<path>")
    # 2. Whole-string absolute path or file: URI (e.g. "/Users/example/My Private File.md").
    if _STANDALONE_PATH_RE.match(cleaned) and ": " not in cleaned:
        return "<path>"
    # 3. Structural regex masking for embedded paths/URIs.
    return _MASK_RE.sub(_replace_match, cleaned)


def _sanitize(value: Any) -> Any:
    """Recursively mask paths and strip ``canonical_path`` keys from any payload structure."""
    if isinstance(value, str):
        return mask_paths(value)
    if isinstance(value, dict):
        return {
            str(k): _sanitize(v)
            for k, v in value.items()
            if str(k) != "canonical_path"
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize(item) for item in value]
    return value


def _error_response(
    role: str, code: str, message: str, *, known_paths: Sequence[str | Path] = ()
) -> AdapterResult:
    masked = mask_paths(message, known_paths=known_paths)
    exit_code = ERROR_CODE_TO_EXIT[code]
    payload: dict[str, Any] = {
        "role": role,
        "ok": False,
        "payload": {"error": {"code": code, "message": masked}},
    }
    return exit_code, payload, f"{code}: {masked}"


def _ok_response(role: str, payload: dict[str, Any]) -> AdapterResult:
    return EXIT_OK, _sanitize({"role": role, "ok": True, "payload": payload}), None


def _map_query_error(role: str, exc: QueryError) -> AdapterResult:
    mapped = _QUERY_ERROR_MAP.get(exc.code)
    if mapped is not None:
        return _error_response(role, mapped, exc.message)
    return _error_response(role, "INDEX_UNAVAILABLE", exc.message)


def _default_config_dir() -> Path:
    return Path(__file__).resolve().parent.parent.parent.parent / "config"


def _default_local_config_path() -> Path:
    return Path.home() / ".config" / "agent-context" / "sources.local.yaml"


def _load_runtime(
    config_dir: Path | None,
    local_config: Path | None,
    *,
    need_ranker: bool,
) -> tuple[AppConfig, StateLayout, RankerConfig | None]:
    cfg_dir = _default_config_dir() if config_dir is None else Path(config_dir)
    local_path = _default_local_config_path() if local_config is None else Path(local_config)
    cfg = load_config(cfg_dir, local_path)
    layout = StateLayout(cfg.local.state_dir)
    ranker = load_ranker_config(cfg_dir) if need_ranker else None
    return cfg, layout, ranker


def _pick_hit(result: object) -> dict[str, Any]:
    return {field: getattr(result, field) for field in HIT_FIELDS}


def _pick_index(freshness: object) -> dict[str, Any]:
    fields = {field: getattr(freshness, field) for field in FRESHNESS_FIELDS}
    observed = fields["observed_state"]
    stale = bool(fields["stale"]) or observed != "clean"
    return {
        "state": observed,
        "generation": fields["index_generation"],
        "stale": stale,
        **fields,
    }


def _validate_scope(scope: str) -> Literal["default", "all"]:
    if scope not in ("default", "all"):
        raise QueryError(INVALID_ARGUMENTS, "scope must be 'default' or 'all'")
    return scope  # type: ignore[return-value]


def _resolve_context(cfg: AppConfig, *, cwd: str | None, project: str | None) -> ProjectContext:
    return resolve_project_context(cwd=cwd, project=project, overrides=cfg.overrides, process_cwd=None)


def _planner_exclude_reason(hit: dict[str, Any]) -> str | None:
    authority = hit.get("authority")
    lifecycle = hit.get("lifecycle")
    policy = hit.get("effective_retrieval_policy")
    if (
        authority == PLANNER_CONSTRAINT_AUTHORITY
        and lifecycle == PLANNER_CONSTRAINT_LIFECYCLE
        and policy != PLANNER_EXCLUDED_POLICY
    ):
        return None
    if lifecycle == "superseded":
        return "superseded"
    if policy == PLANNER_EXCLUDED_POLICY:
        return "policy_excluded"
    if authority != PLANNER_CONSTRAINT_AUTHORITY:
        return "not_approved"
    return "lifecycle_inactive"


def _parse_doc_ref(ref: str) -> tuple[str, str] | None:
    if not isinstance(ref, str) or not ref or ref.startswith("/"):
        return None
    if "/" not in ref:
        return None
    source_root_id, relative_path = ref.split("/", 1)
    if not source_root_id or not relative_path:
        return None
    if relative_path.startswith("/"):
        return None
    parts = relative_path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    return source_root_id, relative_path


def _dedupe_preserve_order(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def extract_citations(report_text: str) -> list[str]:
    """Deterministically extract deduplicated ``[ac:SRC_ID/REL_PATH]`` citations preserving order."""
    return _dedupe_preserve_order(_CITATION_RE.findall(report_text))


def run_explorer(
    text: str,
    *,
    project: str | None = None,
    cwd: str | None = None,
    scope: str = "default",
    limit: int = 10,
    config_dir: Path | None = None,
    local_config: Path | None = None,
    clock: Clock | None = None,
) -> AdapterResult:
    role = "explorer"
    if not isinstance(text, str) or not text.strip():
        return _error_response(role, "USAGE_ERROR", "text must be a non-empty string")
    try:
        validated_scope = _validate_scope(scope)
        cfg, layout, ranker = _load_runtime(config_dir, local_config, need_ranker=True)
        assert ranker is not None
        ctx = _resolve_context(cfg, cwd=cwd, project=project)
        response = search(
            text,
            ctx,
            validated_scope,
            SearchFilters(),
            limit,
            "manual",
            config=cfg,
            layout=layout,
            ranker=ranker,
            clock=clock or _UtcClock(),
        )
    except ConfigError as exc:
        known = [p for p in (config_dir, local_config) if p is not None]
        return _error_response(role, "CONFIG_ERROR", str(exc), known_paths=known)
    except QueryError as exc:
        return _map_query_error(role, exc)

    hits = [_pick_hit(r) for r in response.results]
    index_info = _pick_index(response.freshness)
    warnings = ["INDEX_STALE"] if index_info["stale"] else []
    payload = {
        "query": {"text": text, "scope": validated_scope, "limit": limit},
        "result": "HITS" if hits else "NO_HITS",
        "index": index_info,
        "hits": hits,
        "warnings": warnings,
    }
    return _ok_response(role, payload)


def run_planner(
    text: str,
    *,
    project: str | None = None,
    cwd: str | None = None,
    scope: str = "default",
    limit: int = 10,
    config_dir: Path | None = None,
    local_config: Path | None = None,
    clock: Clock | None = None,
) -> AdapterResult:
    role = "planner"
    if not isinstance(text, str) or not text.strip():
        return _error_response(role, "USAGE_ERROR", "text must be a non-empty string")
    try:
        validated_scope = _validate_scope(scope)
        cfg, layout, ranker = _load_runtime(config_dir, local_config, need_ranker=True)
        assert ranker is not None
        ctx = _resolve_context(cfg, cwd=cwd, project=project)
        response = search(
            text,
            ctx,
            validated_scope,
            SearchFilters(),
            limit,
            "manual",
            config=cfg,
            layout=layout,
            ranker=ranker,
            clock=clock or _UtcClock(),
        )
    except ConfigError as exc:
        known = [p for p in (config_dir, local_config) if p is not None]
        return _error_response(role, "CONFIG_ERROR", str(exc), known_paths=known)
    except QueryError as exc:
        return _map_query_error(role, exc)

    constraints: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for result in response.results:
        hit = _pick_hit(result)
        reason = _planner_exclude_reason(hit)
        if reason is None:
            constraints.append(hit)
        else:
            excluded.append({**hit, "reason": reason})

    index_info = _pick_index(response.freshness)
    warnings = ["INDEX_STALE"] if index_info["stale"] else []
    payload = {
        "query": {"text": text, "scope": validated_scope, "limit": limit},
        "index": index_info,
        "constraints": constraints,
        "excluded": excluded,
        "warnings": warnings,
    }
    return _ok_response(role, payload)


def _verify_docs(
    role: str,
    docs: Sequence[str],
    *,
    project: str | None,
    cwd: str | None,
    scope: str,
    config_dir: Path | None,
    local_config: Path | None,
    clock: Clock | None,
    include_citations: bool,
) -> AdapterResult:
    unique_docs = _dedupe_preserve_order(docs)
    parsed_refs: list[tuple[str, str, str]] = []
    for ref in unique_docs:
        parsed = _parse_doc_ref(ref)
        if parsed is None:
            return _error_response(
                role, "USAGE_ERROR", "invalid document reference (expected SRC_ID/REL_PATH)"
            )
        parsed_refs.append((ref, parsed[0], parsed[1]))

    try:
        validated_scope = _validate_scope(scope)
        cfg, layout, _ = _load_runtime(config_dir, local_config, need_ranker=False)
        ctx = _resolve_context(cfg, cwd=cwd, project=project)
    except ConfigError as exc:
        known = [p for p in (config_dir, local_config) if p is not None]
        return _error_response(role, "CONFIG_ERROR", str(exc), known_paths=known)
    except QueryError as exc:
        return _map_query_error(role, exc)

    checked: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    stale_seen = False
    use_clock = clock or _UtcClock()

    for ref, source_root_id, relative_path in parsed_refs:
        try:
            response = get(
                source_root_id,
                relative_path,
                None,
                _BUILDER_GET_MAX_CHARS,
                ctx,
                validated_scope,
                "manual",
                config=cfg,
                layout=layout,
                clock=use_clock,
            )
        except QueryError as exc:
            if exc.code == NOT_FOUND:
                failures.append(
                    {
                        "doc": ref,
                        "source_root_id": source_root_id,
                        "relative_path": relative_path,
                        "code": "DOC_NOT_FOUND",
                        "reason": mask_paths(exc.message),
                    }
                )
                continue
            if exc.code == NOT_REPRESENTATIVE:
                failures.append(
                    {
                        "doc": ref,
                        "source_root_id": source_root_id,
                        "relative_path": relative_path,
                        "code": "DOC_NOT_REPRESENTATIVE",
                        "reason": mask_paths(exc.message),
                    }
                )
                continue
            return _map_query_error(role, exc)

        index_info = _pick_index(response.freshness)
        if index_info["stale"]:
            stale_seen = True

        doc_hit = _pick_hit(response.document)
        if doc_hit.get("lifecycle") == "superseded":
            failures.append(
                {
                    "doc": ref,
                    "source_root_id": source_root_id,
                    "relative_path": relative_path,
                    "code": "DOC_SUPERSEDED",
                    "reason": "document lifecycle is superseded",
                    "authority": doc_hit.get("authority"),
                    "lifecycle": doc_hit.get("lifecycle"),
                }
            )
            continue

        checked.append(
            {
                "doc": ref,
                "source_root_id": source_root_id,
                "relative_path": relative_path,
                "authority": doc_hit.get("authority"),
                "lifecycle": doc_hit.get("lifecycle"),
                "effective_retrieval_policy": doc_hit.get("effective_retrieval_policy"),
            }
        )

    warnings = ["INDEX_STALE"] if stale_seen else []
    payload: dict[str, Any] = {
        "checked": checked,
        "failures": failures,
        "warnings": warnings,
    }
    if include_citations:
        payload["citations"] = unique_docs

    if failures:
        first_code = str(failures[0]["code"])
        msg = f"{len(failures)} document verification failure(s)"
        sanitized_body = _sanitize({"role": role, "ok": False, "payload": payload})
        return EXIT_VERIFICATION_FAILED, sanitized_body, f"{first_code}: {msg}"

    return _ok_response(role, payload)


def run_builder(
    docs: Sequence[str],
    *,
    project: str | None = None,
    cwd: str | None = None,
    scope: str = "default",
    config_dir: Path | None = None,
    local_config: Path | None = None,
    clock: Clock | None = None,
) -> AdapterResult:
    role = "builder"
    if not docs:
        return _error_response(role, "USAGE_ERROR", "at least one --doc reference is required")
    return _verify_docs(
        role,
        docs,
        project=project,
        cwd=cwd,
        scope=scope,
        config_dir=config_dir,
        local_config=local_config,
        clock=clock,
        include_citations=False,
    )


def run_auditor(
    report_path: str | Path,
    *,
    project: str | None = None,
    cwd: str | None = None,
    scope: str = "default",
    config_dir: Path | None = None,
    local_config: Path | None = None,
    clock: Clock | None = None,
) -> AdapterResult:
    role = "auditor"
    path = Path(report_path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        return _error_response(role, "SOURCE_UNAVAILABLE", f"unable to read report: {reason}")
    try:
        report_text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return _error_response(role, "CORPUS_PARSE_ERROR", f"report is not valid UTF-8: {exc}")

    citations = extract_citations(report_text)
    if not citations:
        payload = {
            "citations": [],
            "checked": [],
            "failures": [],
            "warnings": ["NO_CITATIONS"],
        }
        return _ok_response(role, payload)

    return _verify_docs(
        role,
        citations,
        project=project,
        cwd=cwd,
        scope=scope,
        config_dir=config_dir,
        local_config=local_config,
        clock=clock,
        include_citations=True,
    )
