"""Shared ingest pipeline: plan -> enumerate -> snapshot -> parse -> ownership -> policy ->
fingerprint (spec 4.3). inventory, rebuild, reconcile and `index --paths` (Plan 2a Part B)
all walk the same three functions below over the same PlannedRun, instead of each
re-implementing source planning and per-document ingestion.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from agent_context.adapters import ADAPTERS
from agent_context.adapters.base import (
    Adapter,
    AdapterContext,
    IngestError,
    ParsedDocument,
    SourceFile,
    SourceSnapshot,
    parse_or_error,
    read_snapshot,
)
from agent_context.adapters.discovery import (
    RepoEvidence,
    RepoRecord,
    blocked_repo_paths,
    classify_repo_evidence,
    observe_repos,
    repo_source_root_id,
    scan_root_error_source_root_id,
)
from agent_context.config.models import AppConfig, DiscoveredSource
from agent_context.fingerprint import fingerprint_for
from agent_context.metadata.resolver import PolicyResolver, ResolvedMetadata, ResolveInput
from agent_context.ownership.resolver import OwnershipResult, ProjectResolver
from agent_context.ownership.slug import SlugIndexError, build_slug_index, canonical_path


class DuplicateSourceRootIdError(RuntimeError):
    """Raised by plan_run() when two SourcePlan rows would share one source_root_id, and by
    inventory.run_inventory() if its own report rows ever did. Every (source_root_id,
    relative_path) pair is a unique document identity (spec 5.1), so a shared id would
    make every identity derived from it ambiguous."""

    def __init__(self, duplicate_ids: list[str]) -> None:
        self.duplicate_ids = duplicate_ids
        super().__init__(f"duplicate source_root_id(s): {duplicate_ids}")


def check_unique_source_root_ids(source_root_ids: Iterable[str]) -> None:
    """Raises DuplicateSourceRootIdError for any repeated id; shared by plan_run() and
    inventory.run_inventory()."""
    seen: set[str] = set()
    duplicates: set[str] = set()
    for source_root_id in source_root_ids:
        if source_root_id in seen:
            duplicates.add(source_root_id)
        seen.add(source_root_id)
    if duplicates:
        raise DuplicateSourceRootIdError(sorted(duplicates))


@dataclass(frozen=True)
class SourcePlan:
    source_root_id: str
    kind: str
    adapter: Adapter
    ctx: AdapterContext
    root_path: Path | None
    root_is_canonical: bool
    required: bool
    repo: RepoRecord | None
    planned_error: str | None
    """A discovery-time-known enumeration error (ambiguous/git_error repo, scan-root
    error): enumerate_source() returns it immediately without touching the filesystem."""


@dataclass(frozen=True)
class PlannedRun:
    sources: tuple[SourcePlan, ...]
    repos: tuple[RepoRecord, ...]
    slug_index_errors: tuple[SlugIndexError, ...]
    scan_root_errors: Mapping[str, str]
    scan_root_paths: Mapping[str, Path]
    blocked_repo_paths: tuple[Path, ...]
    """Canonical paths of ambiguous / git_error repos (every observed checkout toplevel, or
    the observed repo path). A marker path under one of them cannot be proven to belong to no
    source (C2); an unrelated path in the same scan root is unaffected."""
    discovery_complete: bool
    """True iff EVERY config.local.scan_root completed observe_repos with no error AND Git
    accepted every repo it found -- independent of whether any discovered_sources entry
    references them, so an unreferenced broken scan root or an unreferenced git_error repo
    still makes this False (never a vacuous success). A repo Git rejects gets a new
    git-error identity, so the repo it replaces looks gone while nothing about it is known
    (spec 3.3)."""
    ownership_complete: bool
    project_resolver: ProjectResolver
    policy_resolver: PolicyResolver


@dataclass(frozen=True)
class EnumerationResult:
    files: tuple[SourceFile, ...]
    error: str | None
    optional_missing: bool


@dataclass(frozen=True)
class IngestedDocument:
    parsed: ParsedDocument
    resolved: ResolvedMetadata
    ownership: OwnershipResult | None
    ingest_fingerprint: str


@dataclass(frozen=True)
class FailedDocument:
    file: SourceFile
    error: IngestError
    ingest_fingerprint: str


def plan_run(config: AppConfig) -> PlannedRun:
    slug_index = build_slug_index(config.local.scan_roots)
    project_resolver = ProjectResolver(config.overrides, slug_index)
    policy_resolver = PolicyResolver(config.policies)
    sources: list[SourcePlan] = []

    for root in config.local.roots:
        policy = config.policies[root.kind]
        adapter = ADAPTERS[root.kind]
        ctx = AdapterContext(root=root, repo=None, policy=policy)
        sources.append(
            SourcePlan(
                source_root_id=root.source_root_id, kind=root.kind, adapter=adapter, ctx=ctx,
                root_path=root.path, root_is_canonical=root.canonical, required=root.required,
                repo=None, planned_error=None,
            )
        )

    # Every configured scan root is observed here, NOT just the ones discovered_sources
    # references -- discovery_complete must never be vacuously True just because nothing
    # happens to reference a broken scan root.
    repo_cache: dict[str, list[RepoEvidence]] = {}
    repo_cache_errors: dict[str, str] = {}
    scan_root_paths: dict[str, Path] = {}
    for scan_root in config.local.scan_roots:
        try:
            scan_root_paths[scan_root.scan_root_id] = canonical_path(scan_root.path, strict=True)
        except OSError as exc:
            repo_cache_errors[scan_root.scan_root_id] = str(exc)
            continue
        try:
            repo_cache[scan_root.scan_root_id] = observe_repos(scan_root)
        except OSError as exc:
            repo_cache_errors[scan_root.scan_root_id] = str(exc)

    all_evidence = [item for items in repo_cache.values() for item in items]
    global_repos = classify_repo_evidence(all_evidence)
    global_repos_by_common_dir = {repo.common_dir: repo for repo in global_repos}

    discovered_by_kind: dict[str, list[DiscoveredSource]] = {}
    for discovered in config.local.discovered_sources:
        discovered_by_kind.setdefault(discovered.kind, []).append(discovered)

    for kind in sorted(discovered_by_kind):
        discovered_list = discovered_by_kind[kind]
        policy = config.policies[kind]
        adapter = ADAPTERS[kind]
        kind_scan_root_ids = {d.scan_root_id for d in discovered_list}

        for scan_root_id in sorted(kind_scan_root_ids & set(repo_cache_errors)):
            source_root_id = scan_root_error_source_root_id(kind, scan_root_id)
            sources.append(
                SourcePlan(
                    source_root_id=source_root_id, kind=kind, adapter=adapter,
                    ctx=AdapterContext(root=None, repo=None, policy=policy),
                    root_path=None, root_is_canonical=False, required=True, repo=None,
                    planned_error=repo_cache_errors[scan_root_id],
                )
            )

        relevant_common_dirs: set[Path] = set()
        for scan_root_id in kind_scan_root_ids:
            for item in repo_cache.get(scan_root_id, []):
                relevant_common_dirs.add(item.common_dir)

        for repo in sorted(
            (global_repos_by_common_dir[d] for d in relevant_common_dirs if d in global_repos_by_common_dir),
            key=lambda r: r.repo_identity,
        ):
            source_root_id = repo_source_root_id(kind, repo.repo_identity)
            ctx = AdapterContext(root=None, repo=repo, policy=policy)
            planned_error: str | None = None
            if repo.status == "git_error":
                planned_error = f"repo discovery error: git rejected this directory ({repo.repo_identity})"
            elif repo.status == "ambiguous":
                planned_error = f"ambiguous repo: no unique main checkout ({repo.repo_identity})"
            sources.append(
                SourcePlan(
                    source_root_id=source_root_id, kind=kind, adapter=adapter, ctx=ctx,
                    root_path=repo.main_checkout, root_is_canonical=False, required=True,
                    repo=repo, planned_error=planned_error,
                )
            )

    check_unique_source_root_ids(s.source_root_id for s in sources)
    return PlannedRun(
        sources=tuple(sources), repos=tuple(global_repos), slug_index_errors=slug_index.errors,
        scan_root_errors=dict(repo_cache_errors), scan_root_paths=scan_root_paths,
        blocked_repo_paths=blocked_repo_paths(all_evidence, global_repos),
        discovery_complete=not repo_cache_errors and all(repo.status != "git_error" for repo in global_repos),
        ownership_complete=not slug_index.errors,
        project_resolver=project_resolver, policy_resolver=policy_resolver,
    )


def enumerate_source(plan: SourcePlan) -> EnumerationResult:
    if plan.planned_error is not None:
        return EnumerationResult(files=(), error=plan.planned_error, optional_missing=False)

    if plan.root_path is None:
        # Defensive only: every SourcePlan with root_path=None also has planned_error set
        # (see plan_run()'s ambiguous/git_error branch), so this is unreachable in
        # practice -- caught here instead of crashing if that invariant is ever violated.
        return EnumerationResult(files=(), error="no root path to enumerate", optional_missing=False)

    if not plan.required:
        try:
            plan.root_path.lstat()
        except FileNotFoundError:
            return EnumerationResult(files=(), error=None, optional_missing=True)

    try:
        files = tuple(plan.adapter.enumerate(plan.ctx, plan.root_path))
    except OSError as exc:
        return EnumerationResult(files=(), error=str(exc), optional_missing=False)
    return EnumerationResult(files=files, error=None, optional_missing=False)


def ingest_document(run: PlannedRun, plan: SourcePlan, f: SourceFile, config: AppConfig) -> IngestedDocument | FailedDocument:
    """Reads `f` once and hands the resulting snapshot to ingest_snapshot(). A caller that
    already has a SourceSnapshot in hand for another reason (e.g. inventory, which also
    needs the raw bytes for its own byte-level metrics) should call ingest_snapshot()
    directly instead, so the file is never read twice for one document."""
    snap_or_error = read_snapshot(f, plan.root_path, max_bytes=plan.ctx.policy.max_file_bytes, chunked=plan.ctx.policy.chunked)
    if isinstance(snap_or_error, IngestError):
        fingerprint = fingerprint_for(plan, f, run, config)
        return FailedDocument(file=f, error=snap_or_error, ingest_fingerprint=fingerprint)
    return ingest_snapshot(run, plan, snap_or_error, config)


def ingest_snapshot(run: PlannedRun, plan: SourcePlan, snap: SourceSnapshot, config: AppConfig) -> IngestedDocument | FailedDocument:
    """The parse/ownership/policy/fingerprint half of ingest_document(), split out (code
    review decision C) so a caller that already read the file for its own reasons never has
    to read it a second time just to get this. Touches no filesystem."""
    f = snap.file
    fingerprint = fingerprint_for(plan, f, run, config)

    parsed_or_error = parse_or_error(plan.adapter, snap, plan.ctx)
    if isinstance(parsed_or_error, IngestError):
        return FailedDocument(file=f, error=parsed_or_error, ingest_fingerprint=fingerprint)
    parsed = parsed_or_error

    ownership = run.project_resolver.resolve_hints(parsed.ownership_hints)
    override = config.overrides.documents.get((plan.source_root_id, f.relative_path))
    resolved = run.policy_resolver.resolve(
        ResolveInput(
            source_kind=plan.kind, root_is_canonical=plan.root_is_canonical,
            candidates=parsed.candidates, override=override, ownership=ownership, signals=parsed.signals,
        )
    )
    return IngestedDocument(parsed=parsed, resolved=resolved, ownership=ownership, ingest_fingerprint=fingerprint)


@dataclass(frozen=True)
class _PathToken:
    prefix: str
    token: str
    kind_rank: int
    """Tie-break when two prefixes have the exact same length (spec 5.6): 0=source root,
    1=scan root, 2=repo common dir -- lower rank wins."""
    id_key: str
    """Second tie-break (same kind_rank, same length): lexicographic by the owning id, so
    the result never depends on config/mapping insertion order."""


class PathNormalizer:
    """Replaces known absolute machine paths with logical tokens before anything is
    written to the index DB (spec 5.6): source roots -> <root:{source_root_id}>, scan
    roots -> <scan_root:{scan_root_id}>, repo common dirs -> <common_dir:{repo_identity}>.
    Built once per PlannedRun (path_normalizer()) and threaded through apply_document()/
    apply_failed_document() via persisted_ownership() below -- this is the ONLY place that
    performs this substitution, so Part B's path-hint recompute gate (spec 3.7/6.5) and the
    writer can never disagree on what a freshly re-ingested document's stored values
    "should" look like.

    Boundary rule (spec 5.6): a prefix matches only when it is not preceded by a path
    character (so "/a/root" never matches inside "/other/a/root") and is followed by "/"
    or end-of-string (so it never matches inside "/a/root2"). Quotes, spaces and other
    punctuation before the path still count as a boundary, which is how OS error
    messages usually embed paths.
    """

    def __init__(self, tokens: Sequence[_PathToken]) -> None:
        # Longest-prefix-first; ties broken by kind_rank then id_key, so the result never
        # depends on insertion/mapping order (spec 5.6).
        dedup: dict[tuple[str, str], _PathToken] = {}
        for tok in tokens:
            if tok.prefix:
                dedup[(tok.prefix, tok.token)] = tok
        self._tokens: tuple[_PathToken, ...] = tuple(
            sorted(dedup.values(), key=lambda t: (-len(t.prefix), t.kind_rank, t.id_key))
        )

    def normalize(self, text: str | None) -> str | None:
        if not text:
            return text
        result = text
        for tok in self._tokens:
            if tok.prefix in result:
                # A callable replacement, not tok.token itself: re.sub() treats
                # backslash sequences ("\1", "\g<name>", ...) in a STRING replacement
                # specially, so a source_root_id/scan_root_id containing one would raise
                # "invalid group reference" or silently substitute a captured group
                # instead of the literal token. A callable's return value is always
                # inserted verbatim.
                result = re.sub(
                    r"(?<![\w.~/-])" + re.escape(tok.prefix) + r"(?=/|$)", lambda _m, _token=tok.token: _token, result
                )
        return result


def path_normalizer(run: PlannedRun, config: AppConfig) -> PathNormalizer:
    """Builds the one PathNormalizer for this run: every source root and scan root
    contributes BOTH its configured spelling and its canonical (symlink-resolved) spelling
    (spec 5.6), and every discovered repo contributes its canonical common_dir."""
    tokens: list[_PathToken] = []
    for root in config.local.roots:
        token = f"<root:{root.source_root_id}>"
        tokens.append(_PathToken(prefix=str(root.path), token=token, kind_rank=0, id_key=root.source_root_id))
        canonical = canonical_path(root.path, strict=False)
        tokens.append(_PathToken(prefix=str(canonical), token=token, kind_rank=0, id_key=root.source_root_id))
    for scan_root in config.local.scan_roots:
        token = f"<scan_root:{scan_root.scan_root_id}>"
        tokens.append(_PathToken(prefix=str(scan_root.path), token=token, kind_rank=1, id_key=scan_root.scan_root_id))
        canonical = run.scan_root_paths.get(scan_root.scan_root_id)
        if canonical is not None:
            tokens.append(_PathToken(prefix=str(canonical), token=token, kind_rank=1, id_key=scan_root.scan_root_id))
    for repo in run.repos:
        token = f"<common_dir:{repo.repo_identity}>"
        tokens.append(_PathToken(prefix=str(repo.common_dir), token=token, kind_rank=2, id_key=repo.repo_identity))
    return PathNormalizer(tokens)


@dataclass(frozen=True)
class PersistedOwnership:
    project_id: str | None
    ownership_status: str
    ownership_evidence: str | None


def persisted_ownership(doc: IngestedDocument, normalizer: PathNormalizer) -> PersistedOwnership:
    """The single source of truth for how an IngestedDocument's ownership fields are
    normalized before being written to (or compared against) the documents table (spec
    3.7/5.6/6.5). writer.apply_document() and Part B's emits_path_hints recompute gate
    MUST both call this -- if they each normalized ownership_evidence independently, a
    freshly re-ingested document could disagree with the stored row on a spelling the
    writer already tokenized, making the gate think every document of that source kind
    changed on every reconcile.

    ownership_status is deliberately always a concrete string (never None): a document
    with zero ownership hints (doc.ownership is None, e.g. a global-scope approved_memory
    doc) is reported as "unknown" -- the same status PolicyResolver's ownership_cap
    already treats identically to an explicit unresolved claim.
    """
    ownership = doc.ownership
    if ownership is None:
        return PersistedOwnership(project_id=None, ownership_status="unknown", ownership_evidence=None)
    evidence_json = json.dumps(
        [{"rule": c.rule, "project_id": c.project_id, "evidence": normalizer.normalize(c.evidence)} for c in ownership.claims]
    )
    return PersistedOwnership(project_id=ownership.project_id, ownership_status=ownership.status, ownership_evidence=evidence_json)
