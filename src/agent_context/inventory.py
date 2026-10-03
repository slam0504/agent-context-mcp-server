"""Read-only metadata inventory: counts per spec 2.8, combining all adapters and PolicyResolver."""
from __future__ import annotations

import dataclasses
import datetime
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_context.adapters import ADAPTERS
from agent_context.adapters.base import AdapterContext, Adapter, IngestError, SourceFile, parse_or_error, read_snapshot
from agent_context.adapters.discovery import (
    RepoEvidence,
    RepoRecord,
    classify_repo_evidence,
    observe_repos,
    repo_source_root_id,
    scan_root_error_source_root_id,
)
from agent_context.config.models import AppConfig, DiscoveredSource, SourceKindPolicy, SourceRoot, StatusMapping
from agent_context.metadata.enums import Lifecycle, classify_enum_value
from agent_context.metadata.frontmatter import QualityIssue
from agent_context.metadata.resolver import PolicyResolver, ResolveInput
from agent_context.ownership.resolver import ProjectResolver
from agent_context.ownership.slug import SlugIndexError, build_slug_index

_TRACKED_FIELDS = ("name", "description", "type", "metadata.type", "status", "confidence", "verified_on", "supersedes", "lifecycle")
_EXPECTED_TYPES: dict[str, type | tuple[type, ...]] = {"verified_on": (str, datetime.date)}
_ALLOWED_FIELD_VALUES: dict[str, frozenset[str]] = {
    "type": frozenset({"user", "feedback", "project", "reference"}),
    "metadata.type": frozenset({"user", "feedback", "project", "reference"}),
}
# "metadata.type" can appear in text two structurally disjoint ways: the literal dotted
# name (e.g. mentioned in prose) and the nested YAML shape `metadata:\n  type: ...` (any
# indentation) that real auto-memory frontmatter actually uses. The two patterns can never
# match the same characters (one requires a literal "." between the words, the other a ":"
# followed by a newline), so counting both and summing never double-counts one occurrence.
_METADATA_TYPE_NESTED_RE = re.compile(r"metadata:\s*\n\s+type:")


@dataclass(frozen=True)
class FieldCounts:
    files_with_valid_frontmatter_field: int
    files_with_text_occurrence: int
    files_with_invalid_frontmatter_field: int
    occurrence_count: int


class DuplicateSourceRootIdError(RuntimeError):
    """Raised by run_inventory() when two report rows share one source_root_id (wave 4 W1
    defense in depth). The id families are disjoint by construction (see
    discovery.repo_source_root_id()), so this firing means an internal invariant broke;
    the inventory fails loudly instead of returning a report whose rows -- and every
    (source_root_id, relative_path) document identity derived from them -- are ambiguous."""

    def __init__(self, duplicate_ids: list[str]) -> None:
        self.duplicate_ids = duplicate_ids
        super().__init__(f"duplicate source_root_id(s) in inventory report: {duplicate_ids}")


@dataclass(frozen=True)
class SourceInventory:
    source_root_id: str
    """Unique across InventoryReport.sources. Three disjoint families: a static root's
    configured id (never contains ":"), "{kind}:repo:{tagged repo identity}" for a
    discovered repo (e.g. "superpowers_docs:repo:remote:github.com/acme/repo"), and
    "{kind}:scan-root-error:{scan_root_id}" for a scan root that could not be discovered
    -- see discovery.repo_source_root_id() for why the latter two can never coincide.
    There is one repo row per (kind, identity) for EVERY candidate identity of every
    relevant repo (RepoRecord.candidate_identities, wave 5 V1); only an identity carried by
    exactly one "ok" repo gets a success row, every other one a non-success row, so an
    identity is never silently missing from a report.
    run_inventory() also checks uniqueness of the final list and raises
    DuplicateSourceRootIdError rather than return a colliding report."""
    kind: str
    file_count: int
    parsed_file_count: int
    total_bytes: int
    fields: Mapping[str, FieldCounts]
    quality: Mapping[str, int]
    ingest_errors: tuple[IngestError, ...]
    status_values: Mapping[str, int]
    effective_policy_counts: Mapping[str, int]
    ownership_counts: Mapping[str, int]
    enumeration_error: str | None
    """None means a clean, complete enumeration (file_count/parsed_file_count are trustworthy
    and ANY file present at discovery time was seen). Non-None covers every way this source's
    file list for this run cannot be trusted as complete or safe to reconcile against — a
    static root's/discovered repo's walk raising OSError, a missing scan root, AND an
    ambiguous discovered repo (status != "ok": no unique main checkout, so file_count=0 here
    is "we don't know", not "really zero"). Plan 2's reconcile step must treat non-None here
    exactly like "do not delete this source's existing documents" — never key that decision on
    file_count alone."""


@dataclass(frozen=True)
class InventoryReport:
    generated_at: str
    sources: tuple[SourceInventory, ...]
    repos: tuple[RepoRecord, ...]
    slug_index_errors: tuple[SlugIndexError, ...] = ()


def _field_value(fm_data: Mapping[str, Any], field_name: str) -> Any:
    if field_name == "metadata.type":
        metadata = fm_data.get("metadata")
        return metadata.get("type") if isinstance(metadata, Mapping) else None
    return fm_data.get(field_name)


def _field_text_occurrence_count(full_text: str, field_name: str) -> int:
    if field_name == "metadata.type":
        return full_text.count("metadata.type") + len(_METADATA_TYPE_NESTED_RE.findall(full_text))
    return full_text.count(field_name)


def _classify_field(
    fm_data: Mapping[str, Any], field_name: str, status_map: Mapping[str, StatusMapping]
) -> tuple[bool, str | None]:
    """Classify a PRESENT field value (caller must check `_field_value(...) is not None`
    first). Returns (is_valid, quality_kind); quality_kind is None when valid, else one of
    "type_error" / "enum_invalid" / "invalid_date"."""
    value = _field_value(fm_data, field_name)

    if field_name == "lifecycle":
        # Delegates to the SAME classify_enum_value() PolicyResolver._frontmatter_lifecycle()
        # uses (agent_context.metadata.enums), instead of this module's own type-check +
        # _ALLOWED_FIELD_VALUES lookup, so the two layers can never independently drift on
        # type_error vs enum_invalid for this field again.
        _, kind = classify_enum_value(value, Lifecycle, aliases={"deprecated": Lifecycle.SUPERSEDED})
        return kind is None, kind

    expected_type = _EXPECTED_TYPES.get(field_name, str)
    if not isinstance(value, expected_type):
        return False, "type_error"

    if field_name == "verified_on":
        if isinstance(value, datetime.date):
            return True, None
        try:
            datetime.date.fromisoformat(value)
        except ValueError:
            return False, "invalid_date"
        return True, None

    if field_name == "status":
        # A status value is valid only if it is a key of THIS source kind's status_map
        # (spec 2.5). status_map={} means the kind declares no statuses at all, so every
        # status value is invalid — there is no "unchecked" bypass for an empty map; an
        # empty map simply has no valid keys. Lookup matches
        # PolicyResolver._frontmatter_lifecycle()'s own convention exactly:
        # str(value).strip().lower() against the status_map keys.
        if str(value).strip().lower() not in status_map:
            return False, "enum_invalid"
        return True, None

    allowed = _ALLOWED_FIELD_VALUES.get(field_name)
    if allowed is not None and str(value).strip().lower() not in allowed:
        return False, "enum_invalid"
    return True, None


def _quality_issue_key(issue: QualityIssue) -> tuple[Any, str]:
    # Dedup key for ONE resolver-level QualityIssue within a single document, chosen so it
    # converges with inventory's own per-field (field_name, kind) keys (below) whenever the
    # two layers flag the same problem — e.g. "lifecycle"/"enum_invalid", independently
    # produced by both _classify_field and PolicyResolver._frontmatter_lifecycle() for the
    # same raw value. This is a GENERIC rule, not a per-field special case: whichever field
    # PolicyResolver validates next (that inventory's _classify_field also tracks) will
    # converge to the same key automatically, with no new code needed here.
    # "unknown_policy_signal" is the one kind that has no field (PolicyResolver.resolve()
    # always sets field=None for it) and CAN legitimately repeat more than once per
    # document — once per distinct unrecognized signal — so it is keyed by its detail
    # (which embeds the specific signal_key) instead of field, to keep those separate
    # instead of collapsing them into one.
    if issue.kind == "unknown_policy_signal":
        return (issue.detail, issue.kind)
    return (issue.field, issue.kind)


def _empty_source_inventory(source_root_id: str, kind: str, enumeration_error: str) -> SourceInventory:
    return SourceInventory(
        source_root_id=source_root_id, kind=kind, file_count=0, parsed_file_count=0, total_bytes=0,
        fields={name: FieldCounts(0, 0, 0, 0) for name in _TRACKED_FIELDS},
        quality={}, ingest_errors=(), status_values={}, effective_policy_counts={},
        ownership_counts={}, enumeration_error=enumeration_error,
    )


def _accumulate_inventory(
    source_root_id: str, kind: str, root_is_canonical: bool, root_path: Path,
    files: Iterable[SourceFile], ctx: AdapterContext, adapter: Adapter,
    project_resolver: ProjectResolver, config: AppConfig, enumeration_error: str | None,
) -> SourceInventory:
    if enumeration_error is not None:
        return _empty_source_inventory(source_root_id, kind, enumeration_error)

    try:
        file_list = list(files)
    except OSError as exc:
        return _empty_source_inventory(source_root_id, kind, str(exc))

    # file_count is the number of ENUMERATED physical files (spec 2.8), fixed as soon as
    # the file list is materialized — it does NOT depend on decode/parse succeeding.
    # parsed_file_count (below) is the subset that actually got far enough to be counted
    # into fields/status_values/effective_policy_counts/ownership_counts/quality.
    file_count = len(file_list)
    parsed_file_count = 0

    fields: dict[str, FieldCounts] = {name: FieldCounts(0, 0, 0, 0) for name in _TRACKED_FIELDS}
    quality: dict[str, int] = {}
    status_values: dict[str, int] = {}
    effective_policy_counts: dict[str, int] = {}
    ownership_counts: dict[str, int] = {}
    ingest_errors: list[IngestError] = []
    total_bytes = 0

    resolver = PolicyResolver(config.policies)

    for source_file in file_list:
        snap_or_error = read_snapshot(source_file, root_path, max_bytes=ctx.policy.max_file_bytes, chunked=ctx.policy.chunked)
        if isinstance(snap_or_error, IngestError):
            ingest_errors.append(snap_or_error)
            continue
        snap = snap_or_error
        parsed_or_error = parse_or_error(adapter, snap, ctx)
        if isinstance(parsed_or_error, IngestError):
            ingest_errors.append(parsed_or_error)
            continue
        doc = parsed_or_error

        parsed_file_count += 1
        # M8: len(snap.data) — the bytes actually read and hashed — not snap.file.size (the
        # enumerate()-time stat), which can be stale by read time (the same TOCTOU window
        # read_snapshot() itself defends against) and is also wrong for a chunked source
        # read in full regardless of its enumerate-time size.
        total_bytes += len(snap.data)

        full_text = snap.data.decode("utf-8", errors="replace")
        fm = doc.candidates.frontmatter

        # Collected here and merged with resolved.quality_issues below (deduplicated via
        # _quality_issue_key), instead of tallying `quality` directly in this loop — a field
        # like "lifecycle" is flagged by BOTH this per-field classification AND
        # PolicyResolver._frontmatter_lifecycle() for the same document, and without
        # merging first, one bad field in one file would count twice in quality instead of
        # once. See _quality_issue_key's docstring for why this is a generic rule rather
        # than a field-specific special case.
        field_quality_issue_keys: set[tuple[Any, str]] = set()

        for field_name in _TRACKED_FIELDS:
            counts = fields[field_name]
            value = _field_value(fm.data, field_name)
            is_valid = False
            is_invalid = False
            if value is not None:
                is_valid, invalid_kind = _classify_field(fm.data, field_name, ctx.policy.status_map)
                is_invalid = not is_valid
                if is_invalid:
                    field_quality_issue_keys.add((field_name, invalid_kind))
            occurrence_count = _field_text_occurrence_count(full_text, field_name)
            fields[field_name] = FieldCounts(
                files_with_valid_frontmatter_field=counts.files_with_valid_frontmatter_field + (1 if is_valid else 0),
                files_with_text_occurrence=counts.files_with_text_occurrence + (1 if occurrence_count > 0 else 0),
                files_with_invalid_frontmatter_field=counts.files_with_invalid_frontmatter_field + (1 if is_invalid else 0),
                occurrence_count=counts.occurrence_count + occurrence_count,
            )

        status_raw = fm.data.get("status")
        if isinstance(status_raw, str):
            status_values[status_raw] = status_values.get(status_raw, 0) + 1

        ownership_result = project_resolver.resolve_hints(doc.ownership_hints)
        if ownership_result is not None:
            ownership_counts[ownership_result.status] = ownership_counts.get(ownership_result.status, 0) + 1
        override = config.overrides.documents.get((source_root_id, source_file.relative_path))
        resolved = resolver.resolve(
            ResolveInput(
                source_kind=kind, root_is_canonical=root_is_canonical,
                candidates=doc.candidates, override=override,
                ownership=ownership_result, signals=doc.signals,
            )
        )
        policy_key = resolved.effective_retrieval_policy.value
        effective_policy_counts[policy_key] = effective_policy_counts.get(policy_key, 0) + 1

        # resolved.quality_issues is a superset of fm.issues: PolicyResolver.resolve()
        # seeds its own quality_issues list from fm.issues and appends enum_invalid /
        # ceiling_clamped / unknown_policy_signal on top. Merge it with this document's
        # field_quality_issue_keys (above) into one deduplicated key set — via
        # _quality_issue_key, which keeps "same field + same kind" as one key (so a field
        # flagged by both layers counts once per document) while keeping distinct
        # "unknown_policy_signal" issues separate (so multiple unrecognized signals in one
        # document still each count) — before tallying `quality` once per key.
        merged_quality_issue_keys = field_quality_issue_keys | {_quality_issue_key(issue) for issue in resolved.quality_issues}
        for _, quality_kind in merged_quality_issue_keys:
            # NOT `kind` — `_accumulate_inventory`'s own `kind` parameter (the source kind,
            # e.g. "approved_memory", used in ResolveInput(source_kind=kind, ...) above and
            # on every later iteration of the file loop) must not be shadowed by this loop
            # variable: Python `for` loops do not introduce a new scope, so naming this
            # `kind` would silently overwrite the enclosing `kind` for every document
            # processed AFTER this one, corrupting their PolicyResolver.resolve() calls
            # with a quality-kind string (e.g. "enum_invalid") instead of a real source
            # kind. Only surfaces with >= 2 documents where the first has a quality issue.
            quality[quality_kind] = quality.get(quality_kind, 0) + 1

    return SourceInventory(
        source_root_id=source_root_id, kind=kind, file_count=file_count, parsed_file_count=parsed_file_count,
        total_bytes=total_bytes, fields=fields, quality=quality, ingest_errors=tuple(ingest_errors),
        status_values=status_values, effective_policy_counts=effective_policy_counts,
        ownership_counts=ownership_counts, enumeration_error=None,
    )


def _inventory_for_static_root(root: SourceRoot, policy: SourceKindPolicy, adapter: Adapter, project_resolver: ProjectResolver, config: AppConfig) -> SourceInventory:
    ctx = AdapterContext(root=root, repo=None, policy=policy)
    enumeration_error: str | None = None
    files: Iterable[SourceFile] = ()
    # F5: root.required (parsed since Task 4, previously unused by any kind) is honored
    # HERE, uniformly for every static-root kind — a directory root (safe_walk) and a
    # single-file root (codex_raw_memories) both go through the exact same lstat() check,
    # so "missing root" is detected the same way regardless of kind, before ever calling
    # adapter.enumerate(). required=False + missing root = zero files, no error.
    # required=True (the default) + missing root falls through to the same enumeration_error
    # path as any other adapter.enumerate() OSError below. lstat() (not .exists(), which on
    # Python 3.14 catches OSError internally and returns False) so a permission-denied root
    # still surfaces as a real error instead of being misreported as "does not exist".
    if not root.required:
        try:
            root.path.lstat()
        except FileNotFoundError:
            return _accumulate_inventory(
                source_root_id=root.source_root_id, kind=root.kind, root_is_canonical=root.canonical, root_path=root.path,
                files=(), ctx=ctx, adapter=adapter, project_resolver=project_resolver,
                config=config, enumeration_error=None,
            )
    try:
        files = list(adapter.enumerate(ctx, root.path))
    except OSError as exc:
        enumeration_error = str(exc)
    return _accumulate_inventory(
        source_root_id=root.source_root_id, kind=root.kind, root_is_canonical=root.canonical, root_path=root.path,
        files=files, ctx=ctx, adapter=adapter, project_resolver=project_resolver,
        config=config, enumeration_error=enumeration_error,
    )


def _inventory_for_discovered_repo(kind: str, repo: RepoRecord, policy: SourceKindPolicy, adapter: Adapter, project_resolver: ProjectResolver, config: AppConfig) -> SourceInventory:
    ctx = AdapterContext(root=None, repo=repo, policy=policy)
    source_root_id = repo_source_root_id(kind, repo.repo_identity)
    files: Iterable[SourceFile] = ()
    enumeration_error: str | None = None
    if repo.status == "ok" and repo.main_checkout is not None:
        # Materializing the adapter's enumerate() generator is inside the same error
        # capture as the static-root case: a repo can become unreadable between discovery
        # and this call, and that must surface as THIS source's enumeration_error, not
        # crash run_inventory() for every other source.
        try:
            files = list(adapter.enumerate(ctx, repo.main_checkout))
        except OSError as exc:
            enumeration_error = str(exc)
    elif repo.status == "git_error":
        # M5: git itself rejected this directory (safe.directory/dubious ownership, a
        # corrupt repo, ...) despite a `.git` marker being present. Same non-success
        # treatment as the ambiguous case below — it must not look like a clean, complete
        # enumeration that just happens to have zero files.
        enumeration_error = f"repo discovery error: git rejected this directory ({repo.repo_identity})"
    else:
        # F4: an ambiguous repo (no unique main checkout) must not look like a clean,
        # complete enumeration that just happens to have zero files — reuse
        # enumeration_error (see its own docstring) so the Plan 2 "don't delete on
        # enumeration_error" contract already covers this case for free.
        enumeration_error = f"ambiguous repo: no unique main checkout ({repo.repo_identity})"
    return _accumulate_inventory(
        source_root_id=source_root_id, kind=kind, root_is_canonical=False,
        # files is only ever non-empty when main_checkout is not None (see the "ok" check
        # above), so read_snapshot() is never actually called with a None/fallback root_path
        # in practice; common_dir is just a type-safe, always-valid fallback value.
        root_path=repo.main_checkout or repo.common_dir,
        files=files, ctx=ctx, adapter=adapter, project_resolver=project_resolver,
        config=config, enumeration_error=enumeration_error,
    )


def _check_unique_source_root_ids(sources: Iterable[SourceInventory]) -> None:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for source in sources:
        if source.source_root_id in seen:
            duplicates.add(source.source_root_id)
        seen.add(source.source_root_id)
    if duplicates:
        raise DuplicateSourceRootIdError(sorted(duplicates))


def run_inventory(config: AppConfig) -> InventoryReport:
    generated_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    slug_index = build_slug_index(config.local.scan_roots)
    project_resolver = ProjectResolver(config.overrides, slug_index)
    sources: list[SourceInventory] = []

    for root in config.local.roots:
        policy = config.policies[root.kind]
        adapter = ADAPTERS[root.kind]
        sources.append(_inventory_for_static_root(root, policy, adapter, project_resolver, config))

    scan_roots_by_id = {sr.scan_root_id: sr for sr in config.local.scan_roots}

    # Wave 2 item 1: discover every DISTINCT scan_root_id referenced by ANY
    # discovered_sources entry exactly once, up front — independent of how many
    # kinds/entries reference it or in what order discovered_sources lists them. Each scan
    # root contributes raw evidence only (observe_repos()); no per-scan-root conclusion is
    # ever merged with another (wave 4 W2).
    repo_cache: dict[str, list[RepoEvidence]] = {}
    repo_cache_errors: dict[str, str] = {}
    for scan_root_id in {d.scan_root_id for d in config.local.discovered_sources}:
        scan_root = scan_roots_by_id.get(scan_root_id)
        if scan_root is None:
            continue
        # A missing/unreadable scan root must become an enumeration_error on every source
        # that depends on it, not crash run_inventory() for every other source.
        try:
            repo_cache[scan_root_id] = observe_repos(scan_root)
        except OSError as exc:
            repo_cache_errors[scan_root_id] = str(exc)

    # Global, order-independent repo view (wave 2 item 1, wave 4 W2): the UNION of every
    # scan root's raw evidence, classified once (classify_repo_evidence: one record per
    # canonical common_dir, decided from all observations of it), with identity
    # collisions resolved across that whole union — so two independent clones of the same
    # remote are caught even when no single scan root ever sees both of them at once.
    # This is also exactly what InventoryReport.repos reports.
    global_repos = classify_repo_evidence(item for items in repo_cache.values() for item in items)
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
            # A scan-root discovery error row lives in its own tagged id family, disjoint
            # from repo rows by construction (wave 4 W1; see repo_source_root_id()).
            source_root_id = scan_root_error_source_root_id(kind, scan_root_id)
            sources.append(_empty_source_inventory(source_root_id, kind, repo_cache_errors[scan_root_id]))

        relevant_common_dirs: set[Path] = set()
        for scan_root_id in kind_scan_root_ids:
            for item in repo_cache.get(scan_root_id, []):
                relevant_common_dirs.add(item.common_dir)

        # InventoryReport.sources gets exactly ONE row per (kind, identity) — never one row
        # per colliding common_dir (wave 2 item 1) — and a row for EVERY candidate identity
        # of every relevant repo (wave 5 V1), not just its display identity. A row is a
        # success only when exactly one repo carries that identity and that repo is "ok"
        # (ok implies it is the repo's only candidate). A git_error repo keeps its own
        # git_error row under its git-error identity. Every other (identity, repos) pair —
        # shared by several common_dirs, or a candidate of an ambiguous/git_error repo —
        # gets a non-success "ambiguous" row, so no identity a repo could be known by is
        # ever silently absent from the report.
        repos_by_identity: dict[str, list[RepoRecord]] = {}
        for common_dir in relevant_common_dirs:
            repo = global_repos_by_common_dir.get(common_dir)
            if repo is not None:
                for identity in repo.candidate_identities:
                    repos_by_identity.setdefault(identity, []).append(repo)

        for identity in sorted(repos_by_identity):
            group = repos_by_identity[identity]
            only = group[0]
            if len(group) == 1 and only.repo_identity == identity and only.status in ("ok", "git_error"):
                repo_for_source = only
            else:
                representative = min(group, key=lambda r: str(r.common_dir))
                repo_for_source = RepoRecord(
                    repo_identity=identity, common_dir=representative.common_dir,
                    main_checkout=None, status="ambiguous", scan_root_id=representative.scan_root_id,
                    candidate_identities=(identity,),
                )
            sources.append(_inventory_for_discovered_repo(kind, repo_for_source, policy, adapter, project_resolver, config))

    _check_unique_source_root_ids(sources)
    return InventoryReport(
        generated_at=generated_at, sources=tuple(sources), repos=tuple(global_repos),
        slug_index_errors=slug_index.errors,
    )


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Path):
        return str(obj)
    raise TypeError(f"not JSON serializable: {obj!r}")


def report_to_json(report: InventoryReport) -> str:
    return json.dumps(dataclasses.asdict(report), indent=2, sort_keys=True, default=_json_default)


def report_to_markdown(report: InventoryReport) -> str:
    lines = ["# agent-context inventory", "", f"Generated at: {report.generated_at}", "", "## Sources", ""]
    lines.append("| source_root_id | kind | file_count | parsed_file_count | total_bytes | enumeration_error |")
    lines.append("|---|---|---|---|---|---|")
    for src in report.sources:
        lines.append(
            f"| {src.source_root_id} | {src.kind} | {src.file_count} | {src.parsed_file_count} | "
            f"{src.total_bytes} | {src.enumeration_error or ''} |"
        )

    lines += ["", "## Field counts", ""]
    for src in report.sources:
        lines.append(f"### {src.source_root_id}")
        lines.append("| field | valid | invalid | text_occurrence | occurrence_count |")
        lines.append("|---|---|---|---|---|")
        for field_name, counts in src.fields.items():
            lines.append(
                f"| {field_name} | {counts.files_with_valid_frontmatter_field} | "
                f"{counts.files_with_invalid_frontmatter_field} | {counts.files_with_text_occurrence} | "
                f"{counts.occurrence_count} |"
            )

    lines += ["", "## Status values", ""]
    for src in report.sources:
        if not src.status_values:
            continue
        lines.append(f"### {src.source_root_id}")
        for status, count in sorted(src.status_values.items()):
            lines.append(f"- {status}: {count}")

    lines += ["", "## Effective policy counts", ""]
    for src in report.sources:
        if not src.effective_policy_counts:
            continue
        lines.append(f"### {src.source_root_id}")
        for policy_name, count in sorted(src.effective_policy_counts.items()):
            lines.append(f"- {policy_name}: {count}")

    lines += ["", "## Data quality issues", ""]
    for src in report.sources:
        if not src.quality:
            continue
        lines.append(f"### {src.source_root_id}")
        for quality_kind, count in sorted(src.quality.items()):
            lines.append(f"- {quality_kind}: {count}")

    lines += ["", "## Ownership", ""]
    for src in report.sources:
        if not src.ownership_counts:
            continue
        lines.append(f"### {src.source_root_id}")
        for status, count in sorted(src.ownership_counts.items()):
            lines.append(f"- {status}: {count}")

    lines += ["", "## Ingest errors", ""]
    for src in report.sources:
        if not src.ingest_errors:
            continue
        lines.append(f"### {src.source_root_id}")
        lines.append("| document_id | error_kind | message |")
        lines.append("|---|---|---|")
        for err in src.ingest_errors:
            # "logical id": (source_root_id, relative_path) — never an absolute path.
            logical_id = f"{err.source_root_id}:{err.relative_path}"
            lines.append(f"| {logical_id} | {err.error_kind} | {err.message} |")

    lines += ["", "## Discovered repos", ""]
    lines.append("| repo_identity | status | scan_root_id | main_checkout | candidate_identities |")
    lines.append("|---|---|---|---|---|")
    for repo in report.repos:
        lines.append(
            f"| {repo.repo_identity} | {repo.status} | {repo.scan_root_id} | {repo.main_checkout or ''} | "
            f"{', '.join(repo.candidate_identities)} |"
        )

    if report.slug_index_errors:
        lines += ["", "## Slug index errors", ""]
        for error in report.slug_index_errors:
            lines.append(f"- [{error.scan_root_id}] {error.path}: {error.message}")

    return "\n".join(lines) + "\n"
