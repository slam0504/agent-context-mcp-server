"""Pure functional domain logic for MemoryLifecycle (M7).

Implements TTL expiration detection, read-only RAG ruling conflict detection,
W001-W008 draft candidate extraction/validation, and offline lifecycle metrics.
Strictly free of OS, filesystem, SQLite, subprocess, or I/O imports.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
import re
from typing import Any

DEFAULT_TTL_DAYS: int = 90
DEFAULT_MIN_VERIFICATIONS: int = 2
RECALL_THRESHOLD: float = 0.90
DRAFT_VALID_RATE_THRESHOLD: float = 0.90

FORBIDDEN_APPROVAL_KEYS: frozenset[str] = frozenset(
    {"approved_by", "approved_at", "approval_ref"}
)
_LOCAL_USERS_PATH_PATTERN: str = "/" + r"Users/[^\s'\"`]+"
DEFAULT_DENY_PATTERNS: tuple[str, ...] = (
    r"https?://",
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}",
    r"file:/+",
    _LOCAL_USERS_PATH_PATTERN,
)

_STALE_STATUSES: frozenset[str] = frozenset({"stale", "expired", "deprecated", "superseded"})
_INACTIVE_RULING_STATUSES: frozenset[str] = frozenset(
    {"superseded", "deprecated", "rejected", "archived"}
)
_ACTIVE_RULING_STATUSES: frozenset[str] = frozenset({"approved", "active"})
_SAFE_DOC_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_YAML_KEY_LINE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*:(?:\s*(.*))?$")
_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")

_POSITIVE_POLARITY_TERMS: frozenset[str] = frozenset(
    {
        "allow",
        "allowed",
        "enable",
        "enabled",
        "auto",
        "direct",
        "bypass",
        "delegate",
        "delegated",
        "writeback",
        "always",
        "on",
        "允許",
        "啟用",
        "自動",
        "直接寫入",
        "下放",
        "放行",
    }
)
_NEGATIVE_POLARITY_TERMS: frozenset[str] = frozenset(
    {
        "forbid",
        "forbidden",
        "prohibit",
        "prohibited",
        "never",
        "disable",
        "disabled",
        "disallow",
        "disallowed",
        "block",
        "blocked",
        "off",
        "manual",
        "readonly",
        "嚴禁",
        "禁止",
        "停用",
        "不得",
        "關閉",
        "廢止",
        "不可",
        "永不",
    }
)
_OPPOSING_STANCE_PAIRS: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"allow", "forbid"}),
        frozenset({"enable", "disable"}),
        frozenset({"enabled", "disabled"}),
        frozenset({"on", "off"}),
        frozenset({"auto", "manual"}),
        frozenset({"delegate", "no_delegate"}),
        frozenset({"direct_write", "approval_required"}),
        frozenset({"active", "deprecated"}),
    }
)


class MemoryLifecycleError(Exception):
    """Base domain error for memory lifecycle operations."""


class EmptySampleError(MemoryLifecycleError):
    """Raised when evaluation samples or metric denominators are zero (fail-closed)."""


class InvalidInputError(MemoryLifecycleError):
    """Raised when domain inputs violate structural or range invariants."""


@dataclass(frozen=True)
class MemoryEntry:
    """Read-only domain representation of a local memory entry."""

    entry_id: str
    title: str
    body: str
    subject: str = ""
    status: str = "active"
    verified_on: str | None = None
    updated_at: str | None = None
    ttl_days: int | None = None
    supersedes: tuple[str, ...] = ()
    doc_id: str | None = None
    tags: tuple[str, ...] = ()
    verification_count: int = 0
    verified_passed: bool = False
    stance: str = ""


@dataclass(frozen=True)
class RagRuling:
    """Read-only domain projection of a formal ruling from rag.sqlite."""

    project: str
    doc_id: str
    title: str
    document_type: str
    status: str
    subject: str = ""
    supersedes: tuple[str, ...] = ()
    superseded_by: tuple[str, ...] = ()
    summary: str = ""
    stance: str = ""


@dataclass(frozen=True)
class StaleCandidate:
    """Local memory entry flagged as expired or stale under TTL policy."""

    entry_id: str
    reference_date: str | None
    date_source: str
    age_days: int | None
    ttl_days: int
    reason: str


@dataclass(frozen=True)
class ConflictCandidate:
    """Suggested demotion for a local memory entry conflicting with a RAG ruling."""

    entry_id: str
    rag_project: str
    rag_doc_id: str
    conflict_type: str
    recommended_action: str
    reason: str
    confidence: float


@dataclass(frozen=True)
class DraftCandidate:
    """Packaged draft candidate and its W001-W008 validation outcome."""

    candidate_id: str
    doc_id: str
    source_entry_ids: tuple[str, ...]
    title: str
    status: str
    markdown: str
    passed_w001_w008: bool
    violations: tuple[str, ...]


@dataclass(frozen=True)
class LifecycleMetrics:
    """Offline evaluation metrics for M7."""

    stale_conflict_detection_recall: float
    stale_conflict_true_positives: int
    stale_conflict_actual_positives: int
    draft_candidate_valid_rate: float
    draft_valid_count: int
    draft_total_count: int


@dataclass(frozen=True)
class LifecycleAnalysis:
    """Complete read-only memory lifecycle analysis result."""

    as_of_date: str
    default_ttl_days: int
    total_entries: int
    rag_available: bool
    rag_rulings_count: int
    stale_candidates: tuple[StaleCandidate, ...]
    conflicts: tuple[ConflictCandidate, ...]
    draft_candidates: tuple[DraftCandidate, ...]


def parse_iso_date(raw: str | date | datetime | None) -> date | None:
    """Parse an ISO-8601 date or datetime string into a ``datetime.date``."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        pass
    try:
        normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
        return datetime.fromisoformat(normalized).date()
    except ValueError:
        return None


def _normalize_key(text: str) -> str:
    return re.sub(r"[\s_-]+", "-", text.strip().lower()).strip("-")


def _tokenize(text: str) -> set[str]:
    return {tok for tok in _TOKEN_RE.findall(text.lower()) if len(tok) >= 2}


def _extract_polarity(text: str) -> str | None:
    lowered = text.lower()
    tokens = _tokenize(lowered)
    has_neg = any(term in tokens or term in lowered for term in _NEGATIVE_POLARITY_TERMS)
    has_pos = any(term in tokens for term in _POSITIVE_POLARITY_TERMS)
    # Explicit negation takes precedence when mixed phrases like "must not allow" appear.
    if has_neg and ("not " in lowered or "不得" in lowered or "禁止" in lowered or "嚴禁" in lowered or "never" in lowered):
        return "negative"
    if has_neg and not has_pos:
        return "negative"
    if has_pos and not has_neg:
        return "positive"
    return None


def _stances_contradict(entry: MemoryEntry, ruling: RagRuling) -> tuple[bool, str]:
    e_stance = _normalize_key(entry.stance)
    r_stance = _normalize_key(ruling.stance)
    if e_stance and r_stance and e_stance != r_stance:
        if frozenset({e_stance, r_stance}) in _OPPOSING_STANCE_PAIRS:
            return True, f"opposing stance ({e_stance} vs {r_stance})"
        return True, f"stance mismatch ({e_stance} vs {r_stance})"

    e_pol = _extract_polarity(f"{entry.title} {entry.body}")
    r_pol = _extract_polarity(f"{ruling.title} {ruling.summary}")
    if e_pol is not None and r_pol is not None and e_pol != r_pol:
        return True, f"opposing directive polarity ({e_pol} vs {r_pol})"
    return False, ""


def _subjects_match(entry: MemoryEntry, ruling: RagRuling) -> bool:
    e_subj = _normalize_key(entry.subject)
    r_subj = _normalize_key(ruling.subject)
    if e_subj and r_subj and e_subj == r_subj:
        return True

    if entry.doc_id and entry.doc_id == ruling.doc_id:
        return True

    e_tokens = _tokenize(entry.subject or entry.title)
    r_tokens = _tokenize(ruling.subject or ruling.title)
    if len(e_tokens) >= 2 and len(r_tokens) >= 2:
        overlap = len(e_tokens & r_tokens)
        union = len(e_tokens | r_tokens)
        if overlap >= 2 and (overlap / union) >= 0.5:
            return True
    return False


def detect_stale_entries(
    entries: Sequence[MemoryEntry],
    *,
    as_of: str | date,
    default_ttl_days: int = DEFAULT_TTL_DAYS,
) -> tuple[StaleCandidate, ...]:
    """Detect expired or stale local memory entries using verified_on / updated_at and TTL."""
    as_of_date = parse_iso_date(as_of)
    if as_of_date is None:
        raise InvalidInputError(f"invalid as_of date: {as_of!r}")
    if isinstance(default_ttl_days, bool) or default_ttl_days < 1:
        raise InvalidInputError(f"default_ttl_days must be >= 1, got {default_ttl_days!r}")

    candidates: list[StaleCandidate] = []
    for entry in entries:
        effective_ttl = (
            entry.ttl_days
            if entry.ttl_days is not None and not isinstance(entry.ttl_days, bool) and entry.ttl_days >= 1
            else default_ttl_days
        )

        ref_date: date | None = None
        date_source = "missing"
        invalid_verified = False

        if entry.verified_on is not None and str(entry.verified_on).strip() != "":
            parsed_verified = parse_iso_date(entry.verified_on)
            if parsed_verified is not None:
                ref_date = parsed_verified
                date_source = "verified_on"
            else:
                invalid_verified = True

        if ref_date is None and not invalid_verified:
            if entry.updated_at is not None and str(entry.updated_at).strip() != "":
                parsed_updated = parse_iso_date(entry.updated_at)
                if parsed_updated is not None:
                    ref_date = parsed_updated
                    date_source = "updated_at"

        age_days = (as_of_date - ref_date).days if ref_date is not None else None
        ref_str = ref_date.isoformat() if ref_date is not None else None
        lowered_status = entry.status.strip().lower()

        if age_days is not None and age_days > effective_ttl:
            candidates.append(
                StaleCandidate(
                    entry_id=entry.entry_id,
                    reference_date=ref_str,
                    date_source=date_source,
                    age_days=age_days,
                    ttl_days=effective_ttl,
                    reason="ttl_expired",
                )
            )
        elif lowered_status in _STALE_STATUSES:
            candidates.append(
                StaleCandidate(
                    entry_id=entry.entry_id,
                    reference_date=ref_str,
                    date_source=date_source,
                    age_days=age_days,
                    ttl_days=effective_ttl,
                    reason="explicit_stale_status",
                )
            )
        elif invalid_verified:
            candidates.append(
                StaleCandidate(
                    entry_id=entry.entry_id,
                    reference_date=None,
                    date_source="verified_on",
                    age_days=None,
                    ttl_days=effective_ttl,
                    reason="invalid_verification_date",
                )
            )
        elif ref_date is None:
            candidates.append(
                StaleCandidate(
                    entry_id=entry.entry_id,
                    reference_date=None,
                    date_source="missing",
                    age_days=None,
                    ttl_days=effective_ttl,
                    reason="missing_verification_date",
                )
            )

    return tuple(candidates)


def detect_rag_conflicts(
    entries: Sequence[MemoryEntry],
    rulings: Sequence[RagRuling],
) -> tuple[ConflictCandidate, ...]:
    """Compare local memory entries against read-only RAG rulings for demotion conflicts."""
    if not rulings:
        return ()

    conflicts: list[ConflictCandidate] = []
    for entry in entries:
        entry_refs = {ref for ref in (entry.doc_id, entry.entry_id) if ref}
        entry_status = entry.status.strip().lower()

        for ruling in rulings:
            ruling_status = ruling.status.strip().lower()

            # 1. Explicit supersession: a ruling supersedes this entry's doc_id/entry_id,
            #    or the entry's linked ruling was superseded by newer rulings.
            if entry_refs & set(ruling.supersedes):
                conflicts.append(
                    ConflictCandidate(
                        entry_id=entry.entry_id,
                        rag_project=ruling.project,
                        rag_doc_id=ruling.doc_id,
                        conflict_type="superseded_by_ruling",
                        recommended_action="demote",
                        reason=f"ruling '{ruling.doc_id}' supersedes local reference",
                        confidence=0.98,
                    )
                )
                continue

            if entry.doc_id and entry.doc_id == ruling.doc_id and ruling.superseded_by:
                conflicts.append(
                    ConflictCandidate(
                        entry_id=entry.entry_id,
                        rag_project=ruling.project,
                        rag_doc_id=ruling.doc_id,
                        conflict_type="superseded_by_ruling",
                        recommended_action="demote",
                        reason=(
                            f"linked ruling '{ruling.doc_id}' superseded by "
                            f"{', '.join(ruling.superseded_by)}"
                        ),
                        confidence=0.98,
                    )
                )
                continue

            if not _subjects_match(entry, ruling):
                continue

            # 2. Status mismatch: local memory is active while RAG ruling is superseded/deprecated.
            if entry_status == "active" and ruling_status in _INACTIVE_RULING_STATUSES:
                conflicts.append(
                    ConflictCandidate(
                        entry_id=entry.entry_id,
                        rag_project=ruling.project,
                        rag_doc_id=ruling.doc_id,
                        conflict_type="status_conflict",
                        recommended_action="demote",
                        reason=f"local entry is active while RAG ruling '{ruling.doc_id}' is {ruling_status}",
                        confidence=0.92,
                    )
                )
                continue

            # 3. Key subject & stance/polarity contradiction against active/approved RAG ruling.
            if ruling_status in _ACTIVE_RULING_STATUSES:
                contradicts, detail = _stances_contradict(entry, ruling)
                if contradicts:
                    conflicts.append(
                        ConflictCandidate(
                            entry_id=entry.entry_id,
                            rag_project=ruling.project,
                            rag_doc_id=ruling.doc_id,
                            conflict_type="subject_contradiction",
                            recommended_action="demote",
                            reason=f"contradicts approved ruling '{ruling.doc_id}': {detail}",
                            confidence=0.90,
                        )
                    )

    return tuple(conflicts)


def validate_draft_markdown(
    raw_text: str,
    *,
    existing_non_draft_doc_ids: Sequence[str] = (),
    deny_patterns: Sequence[str] = DEFAULT_DENY_PATTERNS,
) -> tuple[str, ...]:
    """Validate draft Markdown text against W001-W008 guardrails without touching disk."""
    violations: list[str] = []
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")

    # W007: deny_patterns scan across entire content.
    for pat in deny_patterns:
        if re.search(pat, raw_text) or re.search(pat, normalized):
            violations.append("W007")
            break

    lines = normalized.split("\n")
    if not lines or lines[0] != "---":
        violations.append("W001")
        return tuple(dict.fromkeys(violations))

    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx] == "---":
            end_idx = idx
            break
    if end_idx is None:
        violations.append("W001")
        return tuple(dict.fromkeys(violations))

    fm_lines = lines[1:end_idx]
    if not any(line.strip() and not line.lstrip().startswith("#") for line in fm_lines):
        violations.append("W001")

    scopes: list[tuple[int, set[str]]] = []
    top_status_lines: list[str] = []
    doc_id: str | None = None

    for raw_line in fm_lines:
        if raw_line.startswith("\t"):
            violations.append("W001")
            continue
        stripped = raw_line.rstrip()
        if not stripped.strip() or stripped.lstrip().startswith("#"):
            continue
        leading = len(raw_line) - len(raw_line.lstrip(" "))
        content = stripped[leading:]
        if content == "-" or content.startswith("- "):
            while scopes and scopes[-1][0] >= leading:
                scopes.pop()
            if content.startswith("- "):
                m_item = _YAML_KEY_LINE_RE.match(content[2:])
                if m_item:
                    ikey = m_item.group(1)
                    scopes.append((leading + 2, {ikey}))
                    if ikey in FORBIDDEN_APPROVAL_KEYS:
                        violations.append("W003")
            continue

        while scopes and scopes[-1][0] > leading:
            scopes.pop()

        m_key = _YAML_KEY_LINE_RE.match(content)
        if not m_key:
            # Indented scalar continuation lines are allowed under a parent key.
            if leading == 0:
                violations.append("W001")
            continue

        key = m_key.group(1)
        val = (m_key.group(2) or "").strip()
        if not scopes or scopes[-1][0] < leading:
            scopes.append((leading, {key}))
        elif scopes[-1][0] == leading:
            if key in scopes[-1][1]:
                violations.append("W008")
            else:
                scopes[-1][1].add(key)
        else:
            scopes.append((leading, {key}))

        if key in FORBIDDEN_APPROVAL_KEYS:
            violations.append("W003")

        if leading == 0 and key == "status":
            top_status_lines.append(raw_line)
        if leading == 0 and key == "doc_id" and doc_id is None:
            doc_id = val.strip("'\"")

    # W002: exact top-level `status: draft`.
    if not top_status_lines or any(line != "status: draft" for line in top_status_lines):
        violations.append("W002")

    # W005/W006: safe doc_id without traversal or absolute path.
    if doc_id is not None and doc_id != "":
        if ".." in doc_id or "/" in doc_id or not _SAFE_DOC_ID_RE.match(doc_id):
            violations.append("W006")
        if doc_id in set(existing_non_draft_doc_ids):
            violations.append("W004")

    return tuple(dict.fromkeys(violations))


def _sanitize_draft_text(text: str) -> str:
    cleaned = re.sub(r"https?://\S+", "<redacted-url>", text)
    cleaned = re.sub(
        r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}",
        "<redacted-email>",
        cleaned,
    )
    cleaned = re.sub(r"file:/+\S+", "<path>", cleaned)
    cleaned = re.sub(_LOCAL_USERS_PATH_PATTERN, "<path>", cleaned)
    return cleaned.strip()


def _safe_doc_id(entry: MemoryEntry) -> str:
    raw = entry.doc_id or f"draft-{entry.entry_id}"
    sanitized = re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip("-")
    return sanitized or "draft-memory-entry"


def _render_draft_markdown(entry: MemoryEntry, doc_id: str) -> str:
    safe_title = _sanitize_draft_text(entry.title).replace('"', "'")
    safe_subject = _sanitize_draft_text(entry.subject or entry.title).replace('"', "'")
    safe_body = _sanitize_draft_text(entry.body)
    lines = [
        "---",
        f"doc_id: {doc_id}",
        f'title: "{safe_title}"',
        "status: draft",
        f'subject: "{safe_subject}"',
        f"source_entry_id: {_sanitize_draft_text(entry.entry_id)}",
        f"verification_count: {entry.verification_count}",
    ]
    if entry.verified_on:
        lines.append(f"verified_on: {entry.verified_on}")
    lines.extend(["---", "", f"# {safe_title}", "", safe_body, ""])
    return "\n".join(lines)


def extract_draft_candidates(
    entries: Sequence[MemoryEntry],
    *,
    stale_entry_ids: frozenset[str] = frozenset(),
    conflict_entry_ids: frozenset[str] = frozenset(),
    existing_non_draft_doc_ids: Sequence[str] = (),
    min_verification_count: int = DEFAULT_MIN_VERIFICATIONS,
    deny_patterns: Sequence[str] = DEFAULT_DENY_PATTERNS,
) -> tuple[DraftCandidate, ...]:
    """Package high-frequency verified experiences into W001-W008 draft candidates."""
    if isinstance(min_verification_count, bool) or min_verification_count < 1:
        raise InvalidInputError("min_verification_count must be >= 1")

    non_draft_ids = set(existing_non_draft_doc_ids)
    candidates: list[DraftCandidate] = []
    for entry in entries:
        if entry.entry_id in stale_entry_ids or entry.entry_id in conflict_entry_ids:
            continue
        if entry.status.strip().lower() != "active":
            continue
        if not entry.verified_passed or entry.verification_count < min_verification_count:
            continue

        doc_id = _safe_doc_id(entry)
        if doc_id in non_draft_ids and not doc_id.startswith("draft-"):
            doc_id = f"draft-{doc_id}"
        markdown = _render_draft_markdown(entry, doc_id)
        violations = validate_draft_markdown(
            markdown,
            existing_non_draft_doc_ids=tuple(non_draft_ids),
            deny_patterns=deny_patterns,
        )
        candidates.append(
            DraftCandidate(
                candidate_id=f"cand-{entry.entry_id}",
                doc_id=doc_id,
                source_entry_ids=(entry.entry_id,),
                title=_sanitize_draft_text(entry.title),
                status="draft",
                markdown=markdown,
                passed_w001_w008=len(violations) == 0,
                violations=violations,
            )
        )
    return tuple(candidates)


def compute_stale_conflict_detection_recall(
    samples: Sequence[Mapping[str, Any]],
) -> tuple[float, int, int]:
    """Compute stale_conflict_detection_recall = TP / actual_positives (fail-closed)."""
    if not samples:
        raise EmptySampleError("empty_sample: stale_conflict_detection_recall samples is empty")

    actual_positives = 0
    true_positives = 0
    for idx, sample in enumerate(samples):
        if not isinstance(sample, Mapping):
            raise InvalidInputError(f"sample[{idx}] must be a mapping")
        expected = sample.get("expected_stale_or_conflict")
        detected = sample.get("detected_stale_or_conflict")
        if not isinstance(expected, bool) or not isinstance(detected, bool):
            raise InvalidInputError(
                f"sample[{idx}] requires boolean expected_stale_or_conflict and detected_stale_or_conflict"
            )
        if expected:
            actual_positives += 1
            if detected:
                true_positives += 1

    if actual_positives == 0:
        raise EmptySampleError(
            "empty_sample: no expected_stale_or_conflict=true samples (denominator=0)"
        )
    recall = round(true_positives / actual_positives, 9)
    return recall, true_positives, actual_positives


def compute_draft_candidate_valid_rate(
    samples: Sequence[Mapping[str, Any]],
) -> tuple[float, int, int]:
    """Compute draft_candidate_valid_rate = passed / total (fail-closed on empty)."""
    if not samples:
        raise EmptySampleError("empty_sample: draft_candidate_valid_rate samples is empty")

    valid_count = 0
    for idx, sample in enumerate(samples):
        if not isinstance(sample, Mapping):
            raise InvalidInputError(f"sample[{idx}] must be a mapping")
        passed = sample.get("passed_w001_w008")
        if not isinstance(passed, bool):
            raise InvalidInputError(f"sample[{idx}] requires boolean passed_w001_w008")
        if passed:
            valid_count += 1

    total = len(samples)
    rate = round(valid_count / total, 9)
    return rate, valid_count, total


def analyze_memory_lifecycle(
    entries: Sequence[MemoryEntry],
    rulings: Sequence[RagRuling] = (),
    *,
    as_of: str | date,
    default_ttl_days: int = DEFAULT_TTL_DAYS,
    min_verification_count: int = DEFAULT_MIN_VERIFICATIONS,
    rag_available: bool = False,
    deny_patterns: Sequence[str] = DEFAULT_DENY_PATTERNS,
) -> LifecycleAnalysis:
    """Run full read-only memory lifecycle analysis across TTL, RAG conflicts, and drafts."""
    if not entries:
        raise EmptySampleError("empty_sample: no local memory entries provided")

    as_of_date = parse_iso_date(as_of)
    if as_of_date is None:
        raise InvalidInputError(f"invalid as_of date: {as_of!r}")

    stale_candidates = detect_stale_entries(
        entries, as_of=as_of_date, default_ttl_days=default_ttl_days
    )
    conflicts = detect_rag_conflicts(entries, rulings) if rag_available else ()

    stale_ids = frozenset(item.entry_id for item in stale_candidates)
    conflict_ids = frozenset(item.entry_id for item in conflicts)
    non_draft_doc_ids = tuple(
        r.doc_id for r in rulings if r.status.strip().lower() != "draft"
    )
    draft_candidates = extract_draft_candidates(
        entries,
        stale_entry_ids=stale_ids,
        conflict_entry_ids=conflict_ids,
        existing_non_draft_doc_ids=non_draft_doc_ids,
        min_verification_count=min_verification_count,
        deny_patterns=deny_patterns,
    )

    return LifecycleAnalysis(
        as_of_date=as_of_date.isoformat(),
        default_ttl_days=default_ttl_days,
        total_entries=len(entries),
        rag_available=rag_available,
        rag_rulings_count=len(rulings),
        stale_candidates=stale_candidates,
        conflicts=conflicts,
        draft_candidates=draft_candidates,
    )
