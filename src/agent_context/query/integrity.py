"""Visible-scope ingest integrity summary over a read-only snapshot (P0-1).

Normal paths read only from the caller-provided read-only SQLite connection
(`ingest_errors`, `source_roots`, `documents`, `repos`). Only when a `claude_auto_memory`
error row has no indexed `documents` for its slug and `config.local.scan_roots` is
non-empty does it lazily run read-only `build_slug_index` + `ProjectResolver.for_claude_slug`
to verify forward directory evidence (never writes, never acquires locks, never imports
`adapters` or writer modules). Never returns filenames or paths; counts only
caller-visible, non-excluded errors.
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agent_context.config.models import AppConfig
from agent_context.metadata.enums import RetrievalPolicy, Scope
from agent_context.ownership.resolver import ProjectResolver
from agent_context.ownership.slug import SlugDirectoryIndex, build_slug_index, claude_slug
from agent_context.query.context import ProjectContext


@dataclass(frozen=True)
class IngestIntegrity:
    incomplete: bool
    count: int
    by_kind: dict[str, int]


EMPTY_INGEST_INTEGRITY = IngestIntegrity(incomplete=False, count=0, by_kind={})


def _collect_db_repo_claims(
    conn: sqlite3.Connection,
    *,
    slug: str,
    repos_holder: list[list[tuple[str, str, str, str | None, str]] | None],
    scan_root_paths: dict[str, Path],
) -> tuple[set[str], bool]:
    """Return `(matched_ok_identities, has_error_or_ambiguity)` from DB `repos` for `slug`."""
    if repos_holder[0] is None:
        repos_holder[0] = conn.execute(
            "SELECT repo_identity, common_dir, scan_root_id, main_checkout_relative, status FROM repos"
        ).fetchall()

    db_repo_pids: set[str] = set()
    for repo_identity, common_dir, scan_root_id, main_checkout_relative, status in repos_holder[0]:
        sr_path = scan_root_paths.get(scan_root_id)
        common_path = Path(common_dir)
        if status == "ok":
            if main_checkout_relative is None:
                continue
            matches_sr = sr_path is not None and claude_slug(sr_path / main_checkout_relative) == slug
            matches_common = common_path.name == ".git" and claude_slug(common_path.parent) == slug
            if matches_sr or matches_common:
                db_repo_pids.add(repo_identity)
        else:
            matches_sr = (
                sr_path is not None
                and bool(main_checkout_relative)
                and claude_slug(sr_path / main_checkout_relative) == slug
            )
            if claude_slug(common_path) == slug or matches_sr:
                return set(), True

    if len(db_repo_pids) > 1:
        return set(), True
    return db_repo_pids, False


def _resolve_claude_slug_visibility(
    conn: sqlite3.Connection,
    *,
    source_root_id: str,
    slug: str,
    config: AppConfig,
    project_ids: frozenset[str],
    slug_cache: dict[tuple[str, str], bool],
    repos_holder: list[list[tuple[str, str, str, str | None, str]] | None],
    scan_root_paths: dict[str, Path],
    slug_index_holder: list[SlugDirectoryIndex | None],
    resolver_holder: list[ProjectResolver | None],
) -> bool:
    cache_key = (source_root_id, slug)
    cached = slug_cache.get(cache_key)
    if cached is not None:
        return cached

    def _finish(visible: bool) -> bool:
        slug_cache[cache_key] = visible
        return visible

    db_repo_pids, repo_blocked = _collect_db_repo_claims(
        conn,
        slug=slug,
        repos_holder=repos_holder,
        scan_root_paths=scan_root_paths,
    )
    if repo_blocked:
        return _finish(False)

    prefix = slug + "/"
    doc_rows = conn.execute(
        "SELECT ownership_status, project_id FROM documents "
        "WHERE source_root_id = ? AND substr(relative_path, 1, ?) = ?",
        (source_root_id, len(prefix), prefix),
    ).fetchall()
    if doc_rows:
        if any(status != "resolved" or not pid for status, pid in doc_rows):
            return _finish(False)
        claims: set[str] = {pid for _, pid in doc_rows} | db_repo_pids
        if slug in config.overrides.claude_slug_aliases:
            claims.add(config.overrides.claude_slug_aliases[slug])
        return _finish(len(claims) == 1 and next(iter(claims)) in project_ids)

    if not config.local.scan_roots:
        claims = set(db_repo_pids)
        if slug in config.overrides.claude_slug_aliases:
            claims.add(config.overrides.claude_slug_aliases[slug])
        return _finish(len(claims) == 1 and next(iter(claims)) in project_ids)

    if slug_index_holder[0] is None:
        slug_index_holder[0] = build_slug_index(config.local.scan_roots)
    slug_index = slug_index_holder[0]
    if slug_index.errors:
        return _finish(False)

    if resolver_holder[0] is None:
        resolver_holder[0] = ProjectResolver(config.overrides, slug_index)
    res = resolver_holder[0].for_claude_slug(slug)
    if res.status != "resolved" or not res.project_id:
        return _finish(False)

    claims = {res.project_id} | db_repo_pids
    return _finish(len(claims) == 1 and next(iter(claims)) in project_ids)


def summarize_ingest_integrity(
    conn: sqlite3.Connection,
    *,
    config: AppConfig,
    project_context: ProjectContext,
    scope: Literal["default", "all"],
    mode: Literal["auto", "manual"],
    source_kinds: frozenset[str] | None = None,
) -> IngestIntegrity:
    """Summarize caller-visible, non-excluded rows in `ingest_errors` within `conn`'s snapshot."""
    rows = conn.execute(
        "SELECT e.source_root_id, e.relative_path, e.error_kind, sr.kind "
        "FROM ingest_errors e LEFT JOIN source_roots sr ON sr.source_root_id = e.source_root_id"
    ).fetchall()
    if not rows:
        return EMPTY_INGEST_INTEGRITY

    static_kinds = {r.source_root_id: r.kind for r in config.local.roots}
    scan_root_paths = {sr.scan_root_id: sr.path for sr in config.local.scan_roots}
    slug_cache: dict[tuple[str, str], bool] = {}
    repos_holder: list[list[tuple[str, str, str, str | None, str]] | None] = [None]
    slug_index_holder: list[SlugDirectoryIndex | None] = [None]
    resolver_holder: list[ProjectResolver | None] = [None]
    counts: Counter[str] = Counter()

    for source_root_id, relative_path, error_kind, db_kind in rows:
        kind = db_kind
        if kind is None:
            kind = static_kinds.get(source_root_id)
        if kind is None and ":repo:" in source_root_id:
            kind = source_root_id.split(":repo:", 1)[0]
        if kind is None or kind not in config.policies:
            continue
        if source_kinds is not None and kind not in source_kinds:
            continue

        ov = config.overrides.documents.get((source_root_id, relative_path))
        policy = config.policies[kind]
        eff_policy = (
            ov.retrieval_policy
            if (ov is not None and ov.retrieval_policy is not None)
            else policy.default_policy
        )
        if eff_policy == RetrievalPolicy.EXCLUDED:
            continue
        if mode == "auto" and eff_policy not in (RetrievalPolicy.AUTO_BODY, RetrievalPolicy.AUTO_HINT):
            continue

        if scope == "default":
            eff_scope = ov.scope if (ov is not None and ov.scope is not None) else policy.default_scope
            if eff_scope != Scope.GLOBAL:
                if not project_context.project_ids:
                    continue
                if source_root_id.startswith(f"{kind}:repo:"):
                    repo_id = source_root_id.split(":repo:", 1)[1]
                    if repo_id not in project_context.project_ids:
                        continue
                elif kind == "claude_auto_memory" and "/" in relative_path:
                    slug = relative_path.split("/", 1)[0]
                    if not _resolve_claude_slug_visibility(
                        conn,
                        source_root_id=source_root_id,
                        slug=slug,
                        config=config,
                        project_ids=project_context.project_ids,
                        slug_cache=slug_cache,
                        repos_holder=repos_holder,
                        scan_root_paths=scan_root_paths,
                        slug_index_holder=slug_index_holder,
                        resolver_holder=resolver_holder,
                    ):
                        continue
                else:
                    # Other project-scoped static roots whose ownership cannot be proven without parsing: fail closed.
                    continue

        counts[error_kind] += 1

    if not counts:
        return EMPTY_INGEST_INTEGRITY

    by_kind = {k: counts[k] for k in sorted(counts)}
    total = sum(counts.values())
    return IngestIntegrity(incomplete=True, count=total, by_kind=by_kind)
