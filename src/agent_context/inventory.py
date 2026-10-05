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

from agent_context.adapters.base import IngestError, read_snapshot
from agent_context.adapters.discovery import RepoRecord
from agent_context.config.models import AppConfig, StatusMapping
from agent_context.metadata.enums import Lifecycle, classify_enum_value
from agent_context.metadata.frontmatter import QualityIssue
from agent_context.ownership.slug import SlugIndexError
from agent_context.pipeline import FailedDocument, PlannedRun, SourcePlan, enumerate_source, ingest_snapshot, plan_run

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
    configured id (never contains ":"), "{kind}:repo:{repo identity}" for a discovered
    repo ("{kind}:repo:repo-local:<hash>" or "{kind}:repo:git-error:<hash>"), and
    "{kind}:scan-root-error:{scan_root_id}" for a scan root that could not be discovered
    -- see discovery.repo_source_root_id() for why the latter two can never coincide.
    There is exactly one repo row per (kind, RepoRecord).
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


def _accumulate_inventory(run: PlannedRun, plan: SourcePlan, config: AppConfig) -> SourceInventory:
    """Per-source-row accounting (spec 2.8), built on top of enumerate_source()/
    ingest_snapshot() (Task 2) instead of re-walking/re-parsing files itself.

    Reads each file's snapshot exactly once via read_snapshot(), then hands that same
    SourceSnapshot to ingest_snapshot() for parsing/ownership/policy -- this function's own
    byte-level metrics (`total_bytes`, and `_field_text_occurrence_count`'s full-text scan)
    come from that one read, not a second one (code review decision C). IngestedDocument
    itself still carries no raw bytes, by design -- the write path (Task 4/5) never needs
    them.
    """
    enum_result = enumerate_source(plan)
    if enum_result.error is not None:
        return _empty_source_inventory(plan.source_root_id, plan.kind, enum_result.error)

    file_list = list(enum_result.files)
    file_count = len(file_list)
    parsed_file_count = 0

    fields: dict[str, FieldCounts] = {name: FieldCounts(0, 0, 0, 0) for name in _TRACKED_FIELDS}
    quality: dict[str, int] = {}
    status_values: dict[str, int] = {}
    effective_policy_counts: dict[str, int] = {}
    ownership_counts: dict[str, int] = {}
    ingest_errors: list[IngestError] = []
    total_bytes = 0

    for source_file in file_list:
        snap_or_error = read_snapshot(source_file, plan.root_path, max_bytes=plan.ctx.policy.max_file_bytes, chunked=plan.ctx.policy.chunked)
        if isinstance(snap_or_error, IngestError):
            ingest_errors.append(snap_or_error)
            continue
        snap = snap_or_error

        doc_or_failed = ingest_snapshot(run, plan, snap, config)
        if isinstance(doc_or_failed, FailedDocument):
            ingest_errors.append(doc_or_failed.error)
            continue
        doc = doc_or_failed
        parsed = doc.parsed

        parsed_file_count += 1
        # M8 (Plan 1): len(snap.data) -- the bytes actually read and hashed -- not
        # source_file.size (the enumerate()-time stat), which can be stale by read time.
        total_bytes += len(snap.data)

        full_text = snap.data.decode("utf-8", errors="replace")
        fm = parsed.candidates.frontmatter

        # See _quality_issue_key's docstring: merged with resolved.quality_issues below so
        # a field flagged by both this per-field classification and PolicyResolver counts
        # once per document, not twice.
        field_quality_issue_keys: set[tuple[Any, str]] = set()

        for field_name in _TRACKED_FIELDS:
            counts = fields[field_name]
            value = _field_value(fm.data, field_name)
            is_valid = False
            is_invalid = False
            if value is not None:
                is_valid, invalid_kind = _classify_field(fm.data, field_name, plan.ctx.policy.status_map)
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

        # doc.ownership is the SAME resolve_hints() call ingest_snapshot() already fed into
        # doc.resolved's ownership_cap -- not recomputed here.
        if doc.ownership is not None:
            ownership_counts[doc.ownership.status] = ownership_counts.get(doc.ownership.status, 0) + 1

        resolved = doc.resolved
        policy_key = resolved.effective_retrieval_policy.value
        effective_policy_counts[policy_key] = effective_policy_counts.get(policy_key, 0) + 1

        merged_quality_issue_keys = field_quality_issue_keys | {_quality_issue_key(issue) for issue in resolved.quality_issues}
        for _, quality_kind in merged_quality_issue_keys:
            quality[quality_kind] = quality.get(quality_kind, 0) + 1

    return SourceInventory(
        source_root_id=plan.source_root_id, kind=plan.kind, file_count=file_count, parsed_file_count=parsed_file_count,
        total_bytes=total_bytes, fields=fields, quality=quality, ingest_errors=tuple(ingest_errors),
        status_values=status_values, effective_policy_counts=effective_policy_counts,
        ownership_counts=ownership_counts, enumeration_error=None,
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
    """Orchestration per spec 2.8. Planning and per-document ingestion are fully shared
    with the rest of Plan 2a via pipeline.plan_run()/enumerate_source()/ingest_snapshot()
    (Task 2), so inventory can never observe a different set of scan roots or repos, or
    ingest a document differently, than rebuild/reconcile/index --paths do.

    Code review decision B: an earlier draft of this plan kept a second copy of
    plan_run()'s planning loop here instead of calling pipeline.plan_run() directly,
    because three existing, unmodified Plan 1 tests
    (test_run_inventory_fails_loud_when_two_rows_share_a_source_root_id,
    test_run_inventory_completes_with_ownership_unknown_and_manual_only_when_indexed_dir_becomes_unreadable,
    test_run_inventory_ownership_unknown_and_manual_only_when_a_resolved_alias_coexists_with_a_resolution_error)
    inject faults via `monkeypatch.setattr(inventory_module, "build_slug_index", ...)` /
    `"scan_root_error_source_root_id"`, which only intercepts a bare-name call made from
    code whose __globals__ IS agent_context.inventory. Calling pipeline.plan_run() instead
    moves that exact call into pipeline.py's own globals, so those three tests were updated
    to monkeypatch agent_context.pipeline instead (see tests/test_inventory.py; only the
    patched module and its import changed -- no assertion did).

    One behavioural change from no longer keeping a separate, narrower loop here:
    pipeline.plan_run() observes ALL of config.local.scan_roots (not only the ones
    discovered_sources references), so report.repos can now include a repo discovered
    under a scan_root nothing references. Accepted deliberately so inventory and
    rebuild/reconcile/index --paths never diverge on which scan roots were observed;
    confirmed (see this plan's verification) not to change any existing test's assertions.
    """
    generated_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    run = plan_run(config)
    sources = [_accumulate_inventory(run, plan, config) for plan in run.sources]
    _check_unique_source_root_ids(sources)
    return InventoryReport(
        generated_at=generated_at, sources=tuple(sources), repos=run.repos,
        slug_index_errors=run.slug_index_errors,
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
    lines.append("| repo_identity | status | scan_root_id | main_checkout |")
    lines.append("|---|---|---|---|")
    for repo in report.repos:
        lines.append(f"| {repo.repo_identity} | {repo.status} | {repo.scan_root_id} | {repo.main_checkout or ''} |")

    if report.slug_index_errors:
        lines += ["", "## Slug index errors", ""]
        for error in report.slug_index_errors:
            lines.append(f"- [{error.scan_root_id}] {error.path}: {error.message}")

    return "\n".join(lines) + "\n"
