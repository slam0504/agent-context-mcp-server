"""Pure functional domain logic for MemoryLifecycle (M7).

Implements TTL expiration detection, read-only RAG ruling conflict detection,
W001-W008 draft candidate extraction/validation, and offline lifecycle metrics.
Strictly free of OS, filesystem, SQLite, subprocess, or I/O imports.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
import math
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
CREDENTIAL_DENY_PATTERNS: tuple[str, ...] = (
    r"(?i)\b[A-Za-z0-9_.-]*(?:api[-_]?key|secret(?:[-_]?key)?|access[-_]?token|auth[-_]?token|token|password|passwd)\b['\"]?\s*[:=]\s*['\"]?[^\s'\"`,;]+",
    r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{4,}",
    r"-----BEGIN [A-Z0-9 ]*KEY-----",
    r"\bsk-[A-Za-z0-9_-]{8,}",
    r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{8,}",
    r"\bAKIA[0-9A-Z]{16}\b",
    r"\bxox[baprs]-[A-Za-z0-9-]{8,}",
    r"\bAIza[0-9A-Za-z_-]{20,}",
)
DEFAULT_DENY_PATTERNS: tuple[str, ...] = (
    r"https?://",
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}",
    r"file:/+",
    _LOCAL_USERS_PATH_PATTERN,
    *CREDENTIAL_DENY_PATTERNS,
)

_STALE_STATUSES: frozenset[str] = frozenset({"stale", "expired", "deprecated", "superseded"})
_INACTIVE_RULING_STATUSES: frozenset[str] = frozenset(
    {"superseded", "deprecated", "rejected", "archived"}
)
_ACTIVE_RULING_STATUSES: frozenset[str] = frozenset({"approved", "active"})
_SAFE_DOC_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_YAML_KEY_LINE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*:(?:\s*(.*))?$")
_YAML_SUBSET_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):(?:\s+(.*))?$")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_FENCE_CLOSE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*$")
_FORBIDDEN_KEY_ANYWHERE_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:approved_by|approved_at|approval_ref)(?![A-Za-z0-9_])"
)
_BODY_STATUS_RE = re.compile(r"^\s*(?:-\s+)?status\s*:\s*(.*)$")
_INLINE_STATUS_RE = re.compile(r"(?<![A-Za-z0-9_])status\s*:\s*([^,\}\]\n]+)")
_CREDENTIAL_REGEXES: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pat) for pat in CREDENTIAL_DENY_PATTERNS
)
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
class LifecycleThresholds:
    """Configurable evaluation thresholds for M7 lifecycle metrics."""

    stale_conflict_detection_recall: float = RECALL_THRESHOLD
    draft_candidate_valid_rate: float = DRAFT_VALID_RATE_THRESHOLD

    def __post_init__(self) -> None:
        for field_name, val in (
            ("stale_conflict_detection_recall", self.stale_conflict_detection_recall),
            ("draft_candidate_valid_rate", self.draft_candidate_valid_rate),
        ):
            if (
                isinstance(val, bool)
                or not isinstance(val, (int, float))
                or not math.isfinite(val)
                or val < 0.0
                or val > 1.0
            ):
                raise InvalidInputError(f"{field_name} must be a finite number in [0.0, 1.0]")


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
    excluded_sensitive_count: int = 0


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
        if _is_sensitive_entry(entry):
            continue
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

    ruling_statuses: dict[tuple[str, str], str] = {
        (ruling.project, ruling.doc_id): ruling.status.strip().lower()
        for ruling in rulings
        if ruling.doc_id
    }

    conflicts: list[ConflictCandidate] = []
    for entry in entries:
        if _is_sensitive_entry(entry):
            continue
        entry_refs = {ref for ref in (entry.doc_id, entry.entry_id) if ref}
        linked_ids = {entry.doc_id} if entry.doc_id else set()
        entry_status = entry.status.strip().lower()

        for ruling in rulings:
            ruling_status = ruling.status.strip().lower()

            # 1. Explicit supersession: only approved rulings establish effective supersedes edges,
            #    and reverse superseded_by entries must not originate from unapproved rulings.
            if ruling_status == "approved" and (entry_refs & set(ruling.supersedes)):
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

            effective_superseded_by = tuple(
                sb_id
                for sb_id in ruling.superseded_by
                if (
                    ruling_statuses.get((ruling.project, sb_id)) is None
                    or ruling_statuses.get((ruling.project, sb_id)) == "approved"
                )
            )
            if entry.doc_id and entry.doc_id == ruling.doc_id and effective_superseded_by:
                conflicts.append(
                    ConflictCandidate(
                        entry_id=entry.entry_id,
                        rag_project=ruling.project,
                        rag_doc_id=ruling.doc_id,
                        conflict_type="superseded_by_ruling",
                        recommended_action="demote",
                        reason=(
                            f"linked ruling '{ruling.doc_id}' superseded by "
                            f"{', '.join(effective_superseded_by)}"
                        ),
                        confidence=0.98,
                    )
                )
                continue

            if not _subjects_match(entry, ruling):
                continue

            # 2. Status mismatch: local memory is active while RAG ruling is inactive.
            #    Rejected proposals only invalidate explicitly linked memories, and when a memory
            #    is explicitly linked (entry.doc_id), historical inactive rulings on the same subject
            #    must not demote it unless the memory links directly to that inactive ruling.
            if entry_status == "active" and ruling_status in _INACTIVE_RULING_STATUSES:
                if (ruling_status == "rejected" or linked_ids) and ruling.doc_id not in linked_ids:
                    continue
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


class _YamlSubsetError(Exception):
    """Raised when a YAML-subset block fails strict structural validation."""

    def __init__(self, message: str, line: int) -> None:
        super().__init__(f"line {line}: {message}")
        self.message = message
        self.line = line


def _yaml_scalar(tok: str, line: int) -> Any:
    tok = tok.strip()
    if tok == "":
        raise _YamlSubsetError("empty scalar", line)
    if tok.startswith('"'):
        if not tok.endswith('"') or len(tok) < 2:
            raise _YamlSubsetError("unterminated quoted string", line)
        body = tok[1:-1]
        out: list[str] = []
        i = 0
        while i < len(body):
            ch = body[i]
            if ch == "\\":
                if i + 1 >= len(body) or body[i + 1] not in '"\\':
                    raise _YamlSubsetError("bad escape", line)
                out.append(body[i + 1])
                i += 2
            elif ch == '"':
                raise _YamlSubsetError("unescaped quote", line)
            else:
                out.append(ch)
                i += 1
        return "".join(out)
    if tok == "null":
        return None
    if tok == "true":
        return True
    if tok == "false":
        return False
    if re.fullmatch(r"-?(0|[1-9][0-9]*)", tok):
        return int(tok)
    if tok[0] in "[]{}&*!|>%@`'" or tok.endswith(":"):
        raise _YamlSubsetError(f"unsupported scalar {tok!r}", line)
    return tok


def _yaml_flow_list(tok: str, line: int) -> list[Any]:
    inner = tok[1:-1].strip()
    if inner == "":
        return []
    parts: list[str] = []
    buf: list[str] = []
    in_quotes = False
    i = 0
    while i < len(inner):
        ch = inner[i]
        if ch == '"':
            in_quotes = not in_quotes
            buf.append(ch)
            i += 1
        elif ch == "\\" and in_quotes and i + 1 < len(inner):
            buf.append(ch)
            buf.append(inner[i + 1])
            i += 2
        elif ch == "," and not in_quotes:
            parts.append("".join(buf))
            buf = []
            i += 1
        else:
            buf.append(ch)
            i += 1
    if in_quotes:
        raise _YamlSubsetError("unterminated quoted string in flow list", line)
    parts.append("".join(buf))
    return [_yaml_scalar(p, line) for p in parts]


def _parse_yaml_subset(text: str) -> dict[str, Any]:
    """Pure-stdlib strict YAML-subset parser aligned with ragcore.yamlsubset."""
    lines = text.split("\n")
    items: list[tuple[int, str, int]] = []
    for n, raw in enumerate(lines, 1):
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise _YamlSubsetError("tab indentation", n)
        s = raw.rstrip()
        if s.strip() == "" or s.lstrip().startswith("#"):
            continue
        indent = len(s) - len(s.lstrip(" "))
        if indent % 2:
            raise _YamlSubsetError("indent must be multiple of 2", n)
        items.append((indent, s.strip(), n))
    pos = [0]

    def parse_map(indent: int) -> dict[str, Any]:
        d: dict[str, Any] = {}
        while pos[0] < len(items):
            ind, c, n = items[pos[0]]
            if ind < indent:
                break
            if ind > indent:
                raise _YamlSubsetError("unexpected indent", n)
            m = _YAML_SUBSET_KEY_RE.match(c)
            if not m:
                raise _YamlSubsetError(f"expected key: value, got {c!r}", n)
            key, val = m.group(1), m.group(2)
            if key in d:
                raise _YamlSubsetError(f"duplicate key {key}", n)
            pos[0] += 1
            if val is None or val == "":
                if pos[0] < len(items) and items[pos[0]][0] > indent:
                    nind, nc, _ = items[pos[0]]
                    d[key] = parse_list(nind) if nc.startswith("- ") or nc == "-" else parse_map(nind)
                else:
                    raise _YamlSubsetError(f"key {key} has no value", n)
            elif val.startswith("["):
                if not val.endswith("]"):
                    raise _YamlSubsetError("bad flow list", n)
                d[key] = _yaml_flow_list(val, n)
            else:
                d[key] = _yaml_scalar(val, n)
        return d

    def parse_list(indent: int) -> list[Any]:
        out: list[Any] = []
        while pos[0] < len(items):
            ind, c, n = items[pos[0]]
            if ind < indent:
                break
            if ind > indent:
                raise _YamlSubsetError("unexpected indent", n)
            if c == "-":
                raise _YamlSubsetError("empty list item", n)
            if not c.startswith("- "):
                raise _YamlSubsetError("expected list item", n)
            body = c[2:]
            m = _YAML_SUBSET_KEY_RE.match(body)
            if m:
                items[pos[0]] = (indent + 2, body, n)
                out.append(parse_map(indent + 2))
            else:
                pos[0] += 1
                out.append(_yaml_flow_list(body, n) if body.startswith("[") else _yaml_scalar(body, n))
        return out

    if not items:
        return {}
    if items[0][0] != 0:
        raise _YamlSubsetError("top level must not be indented", items[0][2])
    result = parse_map(0)
    if pos[0] != len(items):
        raise _YamlSubsetError("trailing content", items[pos[0]][2])
    return result


def _strip_optional_quotes(raw_val: str) -> str | None:
    trimmed = raw_val.strip()
    if not trimmed:
        return None
    if len(trimmed) >= 2 and trimmed.startswith('"') and trimmed.endswith('"'):
        return trimmed[1:-1]
    if any(ch in trimmed for ch in ("'", '"', "[", "]", "{", "}", " ")):
        return None
    return trimmed


def _find_forbidden_keys_in_obj(obj: Any, found: set[str]) -> None:
    if isinstance(obj, Mapping):
        for key, val in obj.items():
            if isinstance(key, str) and key in FORBIDDEN_APPROVAL_KEYS:
                found.add(key)
            _find_forbidden_keys_in_obj(val, found)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _find_forbidden_keys_in_obj(item, found)


def _dedupe_block_syntax_check(lines: Sequence[str], dup_indents: Mapping[int, int]) -> bool:
    filtered: list[str] = []
    skipped_blocks: list[list[str]] = []
    current_skip: list[str] | None = None
    skip_below: int | None = None

    for idx, raw_line in enumerate(lines):
        stripped_right = raw_line.rstrip()
        if stripped_right.strip() == "" or stripped_right.lstrip().startswith("#"):
            if skip_below is None:
                filtered.append(raw_line)
            continue

        leading = len(raw_line) - len(raw_line.lstrip(" "))
        if skip_below is not None:
            if leading > skip_below:
                if current_skip is not None:
                    current_skip.append(raw_line[skip_below:])
                continue
            if current_skip is not None:
                skipped_blocks.append(current_skip)
                current_skip = None
            skip_below = None

        if idx in dup_indents:
            skip_below = dup_indents[idx]
            current_skip = [raw_line[skip_below:]]
            continue

        filtered.append(raw_line)

    if current_skip is not None:
        skipped_blocks.append(current_skip)

    try:
        parsed = _parse_yaml_subset("\n".join(filtered))
    except _YamlSubsetError:
        return False
    if not isinstance(parsed, dict):
        return False

    for block in skipped_blocks:
        if not block:
            continue
        first_clean = block[0].lstrip()
        if first_clean.startswith("- "):
            block_text = "\n".join(
                [first_clean[2:]] + [ln[2:] if ln.startswith("  ") else ln for ln in block[1:]]
            )
        else:
            block_text = "\n".join(block)
        try:
            sub_parsed = _parse_yaml_subset(block_text)
        except _YamlSubsetError:
            return False
        if not isinstance(sub_parsed, dict):
            return False
    return True


def _inspect_yaml_block(lines: Sequence[str]) -> tuple[list[str], str | None]:
    """Validate a YAML-subset block for W001, W002, W003, and W008."""
    violations: list[str] = []
    if not any(line.strip() and not line.lstrip().startswith("#") for line in lines):
        violations.append("W001")

    scopes: list[tuple[int, set[str]]] = []
    dup_indents: dict[int, int] = {}
    top_status_lines: list[str] = []
    raw_doc_id: str | None = None

    for idx, raw_line in enumerate(lines):
        stripped_right = raw_line.rstrip()
        if stripped_right.strip() == "" or stripped_right.lstrip().startswith("#"):
            continue

        leading = len(raw_line) - len(raw_line.lstrip(" "))
        content_stripped = stripped_right[leading:].lstrip("\t")

        if content_stripped == "-" or content_stripped.startswith("- "):
            while scopes and scopes[-1][0] >= leading:
                scopes.pop()
            if content_stripped.startswith("- "):
                m_item = _YAML_KEY_LINE_RE.match(content_stripped[2:])
                if m_item:
                    ikey = m_item.group(1)
                    scopes.append((leading + 2, {ikey}))
                    if ikey in FORBIDDEN_APPROVAL_KEYS:
                        violations.append("W003")
            continue

        while scopes and scopes[-1][0] > leading:
            scopes.pop()

        m_key = _YAML_KEY_LINE_RE.match(content_stripped)
        if m_key:
            key = m_key.group(1)
            val_part = m_key.group(2) or ""
            if not scopes or scopes[-1][0] < leading:
                scopes.append((leading, {key}))
            elif scopes[-1][0] == leading:
                if key in scopes[-1][1]:
                    dup_indents[idx] = leading
                    violations.append("W008")
                else:
                    scopes[-1][1].add(key)
            else:
                scopes.append((leading, {key}))

            if key in FORBIDDEN_APPROVAL_KEYS:
                violations.append("W003")

            if leading == 0 and not raw_line.startswith("\t") and key == "status":
                top_status_lines.append(raw_line)
            if (
                leading == 0
                and not raw_line.startswith("\t")
                and key == "doc_id"
                and raw_doc_id is None
            ):
                raw_doc_id = _strip_optional_quotes(val_part)

    w002_emitted = False
    if not top_status_lines or any(line != "status: draft" for line in top_status_lines):
        w002_emitted = True
        violations.append("W002")

    raw_text = "\n".join(lines)
    try:
        parsed = _parse_yaml_subset(raw_text)
    except _YamlSubsetError as exc:
        if exc.message.startswith("duplicate key ") and dup_indents:
            if not _dedupe_block_syntax_check(lines, dup_indents):
                violations.append("W001")
        else:
            violations.append("W001")
    else:
        if not isinstance(parsed, dict):
            violations.append("W001")
        else:
            obj_forbidden: set[str] = set()
            _find_forbidden_keys_in_obj(parsed, obj_forbidden)
            if obj_forbidden:
                violations.append("W003")
            if parsed.get("status") != "draft" and not w002_emitted:
                violations.append("W002")
            if isinstance(parsed.get("doc_id"), str) and parsed["doc_id"]:
                raw_doc_id = parsed["doc_id"]

    return violations, raw_doc_id


def _parse_fence_open(line: str) -> tuple[str, int, str] | None:
    match = _FENCE_OPEN_RE.match(line)
    if not match:
        return None
    marker, info = match.group(1), match.group(2).strip()
    fence_char = marker[0]
    if fence_char == "`" and "`" in info:
        return None
    lang = info.split()[0] if info else ""
    return fence_char, len(marker), lang


def _is_fence_close(line: str, fence_char: str, fence_len: int) -> bool:
    match = _FENCE_CLOSE_RE.match(line)
    if not match:
        return False
    marker = match.group(1)
    return marker[0] == fence_char and len(marker) >= fence_len


def _normalize_status_scalar(raw_val: str) -> str:
    val = raw_val.strip()
    if " #" in val and not val.startswith('"'):
        val = val.split(" #", 1)[0].strip()
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        val = val[1:-1].strip()
    return val


def _inspect_body_and_fenced_entries(
    body_lines: Sequence[str],
    *,
    entry_langs: set[str],
) -> list[str]:
    violations: list[str] = []
    idx = 0
    total = len(body_lines)

    while idx < total:
        fence = _parse_fence_open(body_lines[idx])
        if fence is None:
            idx += 1
            continue

        fence_char, fence_len, lang = fence
        start_idx = idx
        idx += 1
        closed = False
        while idx < total:
            if _is_fence_close(body_lines[idx], fence_char, fence_len):
                closed = True
                break
            idx += 1

        if lang in entry_langs:
            if not closed:
                violations.append("W001")
                break
            inner_lines = body_lines[start_idx + 1 : idx]
            entry_violations, _ = _inspect_yaml_block(inner_lines)
            violations.extend(entry_violations)
        elif not closed:
            break

        idx += 1

    # Scan all body prose and fenced blocks for non-draft `status:` declarations.
    for line in body_lines:
        m_status = _BODY_STATUS_RE.match(line)
        if m_status:
            if _normalize_status_scalar(m_status.group(1)) != "draft":
                violations.append("W002")
            continue
        for m_inline in _INLINE_STATUS_RE.finditer(line):
            if _normalize_status_scalar(m_inline.group(1)) != "draft":
                violations.append("W002")

    return violations


def validate_draft_markdown(
    raw_text: str,
    *,
    existing_non_draft_doc_ids: Sequence[str] = (),
    deny_patterns: Sequence[str] = DEFAULT_DENY_PATTERNS,
    fenced_entry_langs: Sequence[str] = ("decision",),
) -> tuple[str, ...]:
    """Validate draft Markdown text against W001-W008 guardrails aligned with ragcore.writeback."""
    violations: list[str] = []
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")

    # W007: deny_patterns scan across entire content.
    for pat in deny_patterns:
        if re.search(pat, raw_text) or re.search(pat, normalized):
            violations.append("W007")
            break

    # W003: forbid approval keys anywhere (frontmatter, inline mappings, body, fenced-entry).
    if _FORBIDDEN_KEY_ANYWHERE_RE.search(normalized):
        violations.append("W003")

    lines = normalized.split("\n")
    entry_langs = {str(lang).strip() for lang in fenced_entry_langs if str(lang).strip()}
    doc_id: str | None = None
    body_lines: Sequence[str] = ()

    if not lines or lines[0] != "---":
        violations.append("W001")
        body_lines = lines
    else:
        end_idx: int | None = None
        for idx in range(1, len(lines)):
            if lines[idx] == "---":
                end_idx = idx
                break
        if end_idx is None:
            violations.append("W001")
        else:
            fm_lines = lines[1:end_idx]
            body_lines = lines[end_idx + 1 :]
            fm_violations, doc_id = _inspect_yaml_block(fm_lines)
            violations.extend(fm_violations)

    violations.extend(
        _inspect_body_and_fenced_entries(body_lines, entry_langs=entry_langs)
    )

    # W005/W006: safe doc_id without traversal or absolute path.
    if doc_id is not None and doc_id != "":
        if ".." in doc_id or "/" in doc_id or not _SAFE_DOC_ID_RE.match(doc_id):
            violations.append("W006")
        if doc_id in set(existing_non_draft_doc_ids):
            violations.append("W004")

    return tuple(dict.fromkeys(violations))


def has_private_path_segment(raw: str | None) -> bool:
    """Return True if any path segment is '.private' (case-insensitive, fail-closed)."""
    if not raw or not isinstance(raw, str):
        return False
    return any(
        part.lower() == ".private"
        for part in re.split(r"[/\\]+", raw.strip())
        if part
    )


def contains_credential_pattern(text: str) -> bool:
    """Return True if text matches any high-risk credential pattern."""
    if not text:
        return False
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return any(rx.search(text) or rx.search(normalized) for rx in _CREDENTIAL_REGEXES)


def _entry_has_credential(entry: MemoryEntry) -> bool:
    text_values = (
        entry.entry_id,
        entry.doc_id or "",
        entry.title,
        entry.body,
        entry.subject,
        entry.status,
        entry.stance,
        entry.verified_on or "",
        entry.updated_at or "",
        *entry.supersedes,
        *entry.tags,
    )
    return any(contains_credential_pattern(val) for val in text_values if val)


def _is_sensitive_entry(entry: MemoryEntry) -> bool:
    return (
        has_private_path_segment(entry.entry_id)
        or has_private_path_segment(entry.doc_id)
        or _entry_has_credential(entry)
    )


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


def _format_yaml_double_quoted(text: str) -> str:
    single_line = " ".join(text.splitlines()).strip()
    escaped = single_line.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _format_yaml_scalar(text: str) -> str:
    single_line = " ".join(text.splitlines()).strip()
    if (
        single_line
        and single_line not in ("null", "true", "false")
        and not re.fullmatch(r"-?(0|[1-9][0-9]*)", single_line)
        and single_line[0] not in "[]{}&*!|>%@`'\""
        and not single_line.endswith(":")
        and '"' not in single_line
        and "\\" not in single_line
    ):
        return single_line
    return _format_yaml_double_quoted(single_line)


def _render_draft_markdown(entry: MemoryEntry, doc_id: str) -> str:
    safe_title = _sanitize_draft_text(entry.title).replace('"', "'")
    safe_subject = _sanitize_draft_text(entry.subject or entry.title).replace('"', "'")
    safe_entry_id = _sanitize_draft_text(entry.entry_id)
    safe_body = _sanitize_draft_text(entry.body)
    lines = [
        "---",
        f"doc_id: {doc_id}",
        f"title: {_format_yaml_double_quoted(safe_title)}",
        "status: draft",
        f"subject: {_format_yaml_double_quoted(safe_subject)}",
        f"source_entry_id: {_format_yaml_scalar(safe_entry_id)}",
        f"verification_count: {entry.verification_count}",
    ]
    if entry.verified_on:
        lines.append(f"verified_on: {_format_yaml_scalar(str(entry.verified_on))}")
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
        if has_private_path_segment(entry.entry_id) or has_private_path_segment(entry.doc_id):
            continue
        if _entry_has_credential(entry):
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
    public_entries_list: list[MemoryEntry] = []
    excluded_sensitive_count = 0
    for entry in entries:
        if _is_sensitive_entry(entry):
            excluded_sensitive_count += 1
            continue
        public_entries_list.append(entry)
    public_entries = tuple(public_entries_list)
    if not public_entries:
        raise EmptySampleError("empty_sample: no local memory entries provided")

    as_of_date = parse_iso_date(as_of)
    if as_of_date is None:
        raise InvalidInputError(f"invalid as_of date: {as_of!r}")

    stale_candidates = detect_stale_entries(
        public_entries, as_of=as_of_date, default_ttl_days=default_ttl_days
    )
    conflicts = detect_rag_conflicts(public_entries, rulings) if rag_available else ()

    stale_ids = frozenset(item.entry_id for item in stale_candidates)
    conflict_ids = frozenset(item.entry_id for item in conflicts)
    non_draft_doc_ids = tuple(
        r.doc_id for r in rulings if r.status.strip().lower() != "draft"
    )
    draft_candidates = extract_draft_candidates(
        public_entries,
        stale_entry_ids=stale_ids,
        conflict_entry_ids=conflict_ids,
        existing_non_draft_doc_ids=non_draft_doc_ids,
        min_verification_count=min_verification_count,
        deny_patterns=deny_patterns,
    )

    return LifecycleAnalysis(
        as_of_date=as_of_date.isoformat(),
        default_ttl_days=default_ttl_days,
        total_entries=len(public_entries),
        rag_available=rag_available,
        rag_rulings_count=len(rulings),
        stale_candidates=stale_candidates,
        conflicts=conflicts,
        draft_candidates=draft_candidates,
        excluded_sensitive_count=excluded_sensitive_count,
    )
