"""Read-only Use Case orchestration and data source adapters for MemoryLifecycle (M7).

Composes pure domain rules with dependency-injected read-only memory and RAG
sources. Never writes back to local memory or modifies SQLite databases.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import date
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Protocol

from agent_context.metadata.frontmatter import split_frontmatter
from agent_context.memory_lifecycle.domain import (
    DEFAULT_DENY_PATTERNS,
    DEFAULT_MIN_VERIFICATIONS,
    DEFAULT_TTL_DAYS,
    DRAFT_VALID_RATE_THRESHOLD,
    RECALL_THRESHOLD,
    EmptySampleError,
    InvalidInputError,
    LifecycleAnalysis,
    LifecycleMetrics,
    LifecycleThresholds,
    MemoryEntry,
    RagRuling,
    analyze_memory_lifecycle,
    compute_draft_candidate_valid_rate,
    compute_stale_conflict_detection_recall,
    has_private_path_segment,
    validate_draft_markdown,
)

_HTTP_URL_RE = re.compile(r"https?://[^\s'\"()\[\]{}<>`]+")
_WINDOWS_ABS_PATH_RE = re.compile(r"^[A-Za-z]:[/\\].+")
_FAIL_CLOSED_PATH_RE = re.compile(r"(?:file:/+|(?:^|(?<=[\s'\"`:=;,]))/+).*$")
_FAIL_CLOSED_LINE_TOKEN_RE = re.compile(
    r"(?:file:/+[^\s'\"`<>]+|(?:^|(?<=[\s'\"`:=;,]))/+[^\s'\"`<>]+)"
)
_RELATIVE_KEYS: frozenset[str] = frozenset({"entry_id", "doc_id", "rag_doc_id", "candidate_id"})
_PRIVATE_CHECK_KEYS: tuple[str, ...] = (
    "entry_id",
    "memory_id",
    "doc_id",
    "path",
    "source_path",
    "file_path",
    "rel_path",
)


class ResourceUnavailableError(Exception):
    """Raised when a required input path does not exist (exit 2)."""


class ParseInputError(Exception):
    """Raised when a JSON/Markdown/SQLite input cannot be parsed (exit 3)."""


class MemorySource(Protocol):
    """Read-only source of local memory entries."""

    def load_entries(self) -> tuple[MemoryEntry, ...]:
        ...


class RagRulingSource(Protocol):
    """Read-only source of formal RAG rulings."""

    def load_rulings(self) -> tuple[bool, tuple[RagRuling, ...]]:
        ...


def _is_absolute_mask_path(raw: str) -> bool:
    """Return True only for absolute host paths or file: URIs (never relative paths)."""
    s = raw.strip()
    if not s:
        return False
    if s.startswith("/"):
        return len(s) > 1
    if s.startswith("file:/"):
        return True
    return bool(_WINDOWS_ABS_PATH_RE.match(s))


def is_private_filesystem_path(path: str | Path) -> bool:
    """Return True if raw path or os.path.realpath(path) has a '.private' segment (case-insensitive)."""
    raw_str = os.fspath(path)
    if has_private_path_segment(raw_str):
        return True
    try:
        real_str = os.path.realpath(raw_str)
    except OSError:
        return True
    return has_private_path_segment(real_str)


def _mask_single_line(
    text: str,
    *,
    known_paths: Sequence[str | Path] = (),
    preserve_structure: bool = False,
) -> str:
    cleaned = text
    abs_known_paths = {
        str(p) for p in known_paths if _is_absolute_mask_path(str(p))
    }
    for kp in sorted(abs_known_paths, key=len, reverse=True):
        if kp in cleaned:
            cleaned = cleaned.replace(kp, "<path>")

    urls: list[str] = []

    def _stash_url(match: re.Match[str]) -> str:
        idx = len(urls)
        urls.append(match.group(0))
        return f"__AC_ML_URL_{idx}__"

    cleaned = _HTTP_URL_RE.sub(_stash_url, cleaned)
    path_rx = _FAIL_CLOSED_LINE_TOKEN_RE if preserve_structure else _FAIL_CLOSED_PATH_RE
    cleaned = path_rx.sub("<path>", cleaned)
    for idx, url in enumerate(urls):
        cleaned = cleaned.replace(f"__AC_ML_URL_{idx}__", url)
    return cleaned


def mask_paths(
    text: str,
    *,
    known_paths: Sequence[str | Path] = (),
    preserve_newlines: bool = False,
) -> str:
    """Fail-closed masking of absolute host paths and file: URIs in text."""
    if not text:
        return text
    if preserve_newlines:
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        return "\n".join(
            _mask_single_line(line, known_paths=known_paths, preserve_structure=True)
            for line in normalized.split("\n")
        )
    cleaned = " ".join(text.splitlines()).strip()
    return _mask_single_line(cleaned, known_paths=known_paths, preserve_structure=False)


def sanitize_payload(value: Any, *, key: str | None = None, known_paths: Sequence[str | Path] = ()) -> Any:
    """Recursively mask absolute host paths from JSON-serializable payloads."""
    if isinstance(value, str):
        if key in _RELATIVE_KEYS and not value.startswith(("/", "file:/")):
            return value
        return mask_paths(
            value,
            known_paths=known_paths,
            preserve_newlines=(key == "markdown"),
        )
    if isinstance(value, Mapping):
        return {
            str(k): sanitize_payload(v, key=str(k), known_paths=known_paths)
            for k, v in value.items()
            if str(k) != "canonical_path"
        }
    if isinstance(value, (list, tuple)):
        return [sanitize_payload(item, known_paths=known_paths) for item in value]
    return value


def _to_str_tuple(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        val = raw.strip()
        return (val,) if val else ()
    if isinstance(raw, Sequence) and not isinstance(raw, (bytes, bytearray)):
        return tuple(str(item).strip() for item in raw if str(item).strip())
    return ()


def _date_to_str(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, date):
        return raw.isoformat()
    text = str(raw).strip()
    return text or None


def _entry_from_mapping(item: Mapping[str, Any], idx: int) -> MemoryEntry:
    entry_id = str(item.get("entry_id") or item.get("memory_id") or "").strip()
    if not entry_id:
        raise ParseInputError(f"memory entry[{idx}] missing non-empty entry_id")
    title = str(item.get("title") or entry_id)
    body = str(item.get("body") or "")
    ttl_raw = item.get("ttl_days")
    ttl_days = int(ttl_raw) if isinstance(ttl_raw, int) and not isinstance(ttl_raw, bool) else None
    vc_raw = item.get("verification_count", 0)
    verification_count = (
        int(vc_raw) if isinstance(vc_raw, int) and not isinstance(vc_raw, bool) else 0
    )
    return MemoryEntry(
        entry_id=entry_id,
        title=title,
        body=body,
        subject=str(item.get("subject") or ""),
        status=str(item.get("status") or "active"),
        verified_on=_date_to_str(item.get("verified_on")),
        updated_at=_date_to_str(item.get("updated_at")),
        ttl_days=ttl_days,
        supersedes=_to_str_tuple(item.get("supersedes")),
        doc_id=str(item["doc_id"]).strip() if item.get("doc_id") else None,
        tags=_to_str_tuple(item.get("tags")),
        verification_count=verification_count,
        verified_passed=bool(item.get("verified_passed", False)),
        stance=str(item.get("stance") or ""),
    )


def _mapping_has_private_path(item: Mapping[str, Any]) -> bool:
    for field_name in _PRIVATE_CHECK_KEYS:
        val = item.get(field_name)
        if isinstance(val, str) and has_private_path_segment(val):
            return True
    return False


class JsonMemorySource:
    """Loads local memory entries from a JSON fixture file (read-only)."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)

    def load_entries(self) -> tuple[MemoryEntry, ...]:
        if is_private_filesystem_path(self._path):
            return ()
        if not self._path.is_file():
            raise ResourceUnavailableError("memory fixture file not found")
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ParseInputError(f"failed to parse memory fixture JSON: {exc}") from exc

        raw_entries = payload.get("samples", payload.get("entries")) if isinstance(payload, Mapping) else payload
        if not isinstance(raw_entries, list):
            raise ParseInputError("memory fixture must contain a list of entries or 'samples'")
        entries: list[MemoryEntry] = []
        for idx, item in enumerate(raw_entries):
            if isinstance(item, Mapping) and _mapping_has_private_path(item):
                continue
            entries.append(_entry_from_mapping(item, idx))
        return tuple(entries)


class MarkdownDirMemorySource:
    """Loads local memory entries from Markdown files under a directory (read-only)."""

    def __init__(self, directory: Path) -> None:
        self._dir = Path(directory)

    def load_entries(self) -> tuple[MemoryEntry, ...]:
        if is_private_filesystem_path(self._dir):
            return ()
        if not self._dir.is_dir():
            raise ResourceUnavailableError("memory directory not found")

        entries: list[MemoryEntry] = []
        for md_path in sorted(self._dir.rglob("*.md")):
            if is_private_filesystem_path(md_path):
                continue
            if not md_path.is_file():
                continue
            rel_path = md_path.relative_to(self._dir)
            if has_private_path_segment(rel_path.as_posix()):
                continue
            rel = rel_path.as_posix()
            try:
                text = md_path.read_text(encoding="utf-8")
            except OSError as exc:
                raise ParseInputError(f"failed to read markdown file {rel}: {exc}") from exc
            fm = split_frontmatter(text)
            data = fm.data
            if _mapping_has_private_path(data):
                continue
            entry_id = str(data.get("entry_id") or rel)
            if has_private_path_segment(entry_id):
                continue
            title = str(data.get("title") or data.get("name") or md_path.stem)
            ttl_raw = data.get("ttl_days")
            ttl_days = int(ttl_raw) if isinstance(ttl_raw, int) and not isinstance(ttl_raw, bool) else None
            vc_raw = data.get("verification_count", 0)
            verification_count = (
                int(vc_raw) if isinstance(vc_raw, int) and not isinstance(vc_raw, bool) else 0
            )
            entries.append(
                MemoryEntry(
                    entry_id=entry_id,
                    title=title,
                    body=fm.body.strip(),
                    subject=str(data.get("subject") or ""),
                    status=str(data.get("status") or "active"),
                    verified_on=_date_to_str(data.get("verified_on")),
                    updated_at=_date_to_str(data.get("updated_at")),
                    ttl_days=ttl_days,
                    supersedes=_to_str_tuple(data.get("supersedes")),
                    doc_id=str(data["doc_id"]).strip() if data.get("doc_id") else None,
                    tags=_to_str_tuple(data.get("tags")),
                    verification_count=verification_count,
                    verified_passed=bool(data.get("verified_passed", False)),
                    stance=str(data.get("stance") or ""),
                )
            )
        return tuple(entries)


class SqliteRagRulingSource:
    """Strictly read-only SQLite reader for rag.sqlite rulings with graceful fallback."""

    def __init__(self, rag_db_path: Path | None) -> None:
        self._path = Path(rag_db_path) if rag_db_path is not None else None

    def load_rulings(self) -> tuple[bool, tuple[RagRuling, ...]]:
        if self._path is None or is_private_filesystem_path(self._path):
            return False, ()
        if not self._path.is_file():
            return False, ()

        resolved = Path(os.path.realpath(os.fspath(self._path)))
        uri = f"file:{resolved}?mode=ro"
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(uri, uri=True)
            conn.execute("PRAGMA query_only=ON")

            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "docs" not in tables:
                raise ParseInputError("rag.sqlite missing required 'docs' table")

            rows = conn.execute(
                "SELECT project, doc_id, title, document_type, status, supersedes_json, fm_json FROM docs"
            ).fetchall()
            doc_statuses: dict[tuple[str, str], str] = {
                (str(project), str(doc_id)): str(status).strip().lower()
                for project, doc_id, _title, _doc_type, status, _supersedes_json, _fm_json in rows
            }

            # Only approved documents establish effective supersedes / reverse superseded_by edges.
            superseded_by_map: dict[tuple[str, str], list[str]] = {}
            for project, doc_id, _title, _doc_type, status, supersedes_json, _fm_json in rows:
                proj_str = str(project)
                doc_str = str(doc_id)
                if str(status).strip().lower() != "approved":
                    continue
                for target_id in _parse_json_list(supersedes_json):
                    superseded_by_map.setdefault((proj_str, target_id), []).append(doc_str)

            if "doc_edges" in tables:
                for project_id, src_id, tgt_id, rel_type in conn.execute(
                    "SELECT project_id, source_doc_id, target_doc_id, relation_type FROM doc_edges"
                ).fetchall():
                    proj_str = str(project_id)
                    src_str = str(src_id)
                    tgt_str = str(tgt_id)
                    if rel_type == "supersedes":
                        if doc_statuses.get((proj_str, src_str)) == "approved":
                            superseded_by_map.setdefault((proj_str, tgt_str), []).append(src_str)
                    elif rel_type == "superseded_by":
                        if doc_statuses.get((proj_str, tgt_str)) == "approved":
                            superseded_by_map.setdefault((proj_str, src_str), []).append(tgt_str)

            chunk_summaries: dict[tuple[str, str], str] = {}
            if "chunk_meta" in tables:
                for project_id, doc_id, text in conn.execute(
                    "SELECT project, doc_id, text FROM chunk_meta ORDER BY ord ASC"
                ).fetchall():
                    key = (project_id, doc_id)
                    if key not in chunk_summaries and text:
                        chunk_summaries[key] = str(text)

            rulings: list[RagRuling] = []
            for project, doc_id, title, doc_type, status, supersedes_json, fm_json in rows:
                proj_str = str(project)
                doc_str = str(doc_id)
                norm_status = str(status).strip().lower()
                supersedes_list = (
                    _parse_json_list(supersedes_json) if norm_status == "approved" else []
                )
                fm_dict = _parse_json_dict(fm_json)
                subject = str(fm_dict.get("subject") or "")
                stance = str(fm_dict.get("stance") or "")
                summary = str(fm_dict.get("summary") or chunk_summaries.get((project, doc_id), ""))
                sup_by_fm = tuple(
                    sb_id
                    for sb_id in _to_str_tuple(fm_dict.get("superseded_by"))
                    if doc_statuses.get((proj_str, sb_id)) == "approved"
                )
                sup_by_edges = tuple(superseded_by_map.get((proj_str, doc_str), ()))
                sup_by = tuple(dict.fromkeys((*sup_by_fm, *sup_by_edges)))
                rulings.append(
                    RagRuling(
                        project=proj_str,
                        doc_id=doc_str,
                        title=str(title),
                        document_type=str(doc_type),
                        status=str(status),
                        subject=subject,
                        supersedes=tuple(supersedes_list),
                        superseded_by=sup_by,
                        summary=summary,
                        stance=stance,
                    )
                )
            return True, tuple(rulings)
        except sqlite3.Error as exc:
            raise ParseInputError(f"failed to read rag.sqlite in read-only mode: {exc}") from exc
        finally:
            if conn is not None:
                conn.close()


def _parse_json_list(raw: Any) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        return []
    if isinstance(parsed, list):
        return [str(x).strip() for x in parsed if str(x).strip()]
    return []


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def run_lifecycle_check(
    memory_source: MemorySource,
    rag_source: RagRulingSource | None = None,
    *,
    as_of: str | date,
    default_ttl_days: int = DEFAULT_TTL_DAYS,
    min_verification_count: int = DEFAULT_MIN_VERIFICATIONS,
    preloaded_rulings: tuple[bool, Sequence[RagRuling]] | None = None,
) -> LifecycleAnalysis:
    """Execute read-only memory lifecycle analysis using injected sources or preloaded rulings."""
    entries = memory_source.load_entries()
    if preloaded_rulings is not None:
        raw_available, raw_rulings = preloaded_rulings
        rag_available = bool(raw_available)
        rulings = tuple(raw_rulings)
    elif rag_source is not None:
        rag_available, rulings = rag_source.load_rulings()
    else:
        rag_available, rulings = False, ()
    return analyze_memory_lifecycle(
        entries,
        rulings,
        as_of=as_of,
        default_ttl_days=default_ttl_days,
        min_verification_count=min_verification_count,
        rag_available=rag_available,
    )


def evaluate_lifecycle_with_fixtures(
    analysis: LifecycleAnalysis,
    *,
    labels_path: Path | None = None,
    draft_fixture_path: Path | None = None,
    rulings: Sequence[RagRuling] = (),
    deny_patterns: Sequence[str] = DEFAULT_DENY_PATTERNS,
) -> LifecycleMetrics:
    """Evaluate stale/conflict detection recall and draft candidate validity rate against fixtures."""
    stale_or_conflict_ids = {c.entry_id for c in analysis.stale_candidates} | {
        c.entry_id for c in analysis.conflicts
    }

    recall_samples: list[dict[str, Any]] = []
    if labels_path is not None:
        if is_private_filesystem_path(labels_path):
            raise ResourceUnavailableError("labels fixture path in .private is forbidden")
        if not labels_path.is_file():
            raise ResourceUnavailableError("labels fixture file not found")
        try:
            labels_payload = json.loads(labels_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ParseInputError(f"failed to parse labels fixture JSON: {exc}") from exc
        raw_samples = (
            labels_payload.get("samples", [])
            if isinstance(labels_payload, Mapping)
            else labels_payload
        )
        if not isinstance(raw_samples, list):
            raise ParseInputError("labels fixture must contain a list of samples")
        for idx, item in enumerate(raw_samples):
            if not isinstance(item, Mapping):
                raise ParseInputError(f"label sample[{idx}] must be an object")
            mem_id = str(item.get("memory_id") or item.get("entry_id") or "").strip()
            expected = item.get("expected_stale_or_conflict")
            if not mem_id or not isinstance(expected, bool):
                raise ParseInputError(
                    f"label sample[{idx}] requires memory_id and boolean expected_stale_or_conflict"
                )
            recall_samples.append(
                {
                    "memory_id": mem_id,
                    "expected_stale_or_conflict": expected,
                    "detected_stale_or_conflict": mem_id in stale_or_conflict_ids,
                }
            )
    recall, tp, positives = compute_stale_conflict_detection_recall(recall_samples)

    draft_samples: list[dict[str, Any]] = []
    non_draft_doc_ids = tuple(r.doc_id for r in rulings if r.status.strip().lower() != "draft")
    if draft_fixture_path is not None:
        if is_private_filesystem_path(draft_fixture_path):
            raise ResourceUnavailableError("draft fixture path in .private is forbidden")
        if not draft_fixture_path.is_file():
            raise ResourceUnavailableError("draft fixture file not found")
        try:
            draft_payload = json.loads(draft_fixture_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ParseInputError(f"failed to parse draft fixture JSON: {exc}") from exc
        raw_drafts = (
            draft_payload.get("samples", [])
            if isinstance(draft_payload, Mapping)
            else draft_payload
        )
        if not isinstance(raw_drafts, list):
            raise ParseInputError("draft fixture must contain a list of samples")
        for idx, item in enumerate(raw_drafts):
            if not isinstance(item, Mapping):
                raise ParseInputError(f"draft sample[{idx}] must be an object")
            cand_id = str(item.get("candidate_id") or "").strip()
            markdown = item.get("markdown")
            expected_valid = item.get("expected_valid")
            if not cand_id or not isinstance(markdown, str) or not isinstance(expected_valid, bool):
                raise ParseInputError(
                    f"draft sample[{idx}] requires candidate_id, markdown, and boolean expected_valid"
                )
            violations = validate_draft_markdown(
                markdown,
                existing_non_draft_doc_ids=non_draft_doc_ids,
                deny_patterns=deny_patterns,
            )
            draft_samples.append(
                {
                    "candidate_id": cand_id,
                    "expected_valid": expected_valid,
                    "passed_w001_w008": len(violations) == 0,
                }
            )
    else:
        for cand in analysis.draft_candidates:
            draft_samples.append(
                {
                    "candidate_id": cand.candidate_id,
                    "expected_valid": True,
                    "passed_w001_w008": cand.passed_w001_w008,
                }
            )

    valid_rate, valid_count, total_count = compute_draft_candidate_valid_rate(draft_samples)
    return LifecycleMetrics(
        stale_conflict_detection_recall=recall,
        stale_conflict_true_positives=tp,
        stale_conflict_actual_positives=positives,
        draft_candidate_valid_rate=valid_rate,
        draft_valid_count=valid_count,
        draft_total_count=total_count,
    )


def load_thresholds(path: Path | None = None) -> LifecycleThresholds:
    """Load lifecycle evaluation thresholds from JSON, falling back to defaults."""
    if path is None:
        return LifecycleThresholds()
    cfg_path = Path(path)
    if is_private_filesystem_path(cfg_path):
        raise ResourceUnavailableError("thresholds path in .private is forbidden")
    if not cfg_path.is_file():
        raise ResourceUnavailableError("thresholds file not found")
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ParseInputError(f"failed to parse thresholds JSON: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise ParseInputError("thresholds JSON must be an object")

    data = (
        raw["thresholds"]
        if (
            "thresholds" in raw
            and isinstance(raw.get("thresholds"), Mapping)
            and "stale_conflict_detection_recall" not in raw
            and "draft_candidate_valid_rate" not in raw
        )
        else raw
    )

    recall_raw = data.get(
        "stale_conflict_detection_recall",
        data.get("stale_conflict_detection_recall_min", RECALL_THRESHOLD),
    )
    draft_raw = data.get(
        "draft_candidate_valid_rate",
        data.get("draft_candidate_valid_rate_min", DRAFT_VALID_RATE_THRESHOLD),
    )
    if isinstance(recall_raw, bool) or not isinstance(recall_raw, (int, float)):
        raise InvalidInputError("stale_conflict_detection_recall must be a finite number in [0.0, 1.0]")
    if isinstance(draft_raw, bool) or not isinstance(draft_raw, (int, float)):
        raise InvalidInputError("draft_candidate_valid_rate must be a finite number in [0.0, 1.0]")
    return LifecycleThresholds(
        stale_conflict_detection_recall=float(recall_raw),
        draft_candidate_valid_rate=float(draft_raw),
    )


def analysis_to_dict(
    analysis: LifecycleAnalysis,
    *,
    metrics: LifecycleMetrics | None = None,
    thresholds: LifecycleThresholds | None = None,
    known_paths: Sequence[str | Path] = (),
    existing_non_draft_doc_ids: Sequence[str] = (),
    deny_patterns: Sequence[str] = DEFAULT_DENY_PATTERNS,
) -> dict[str, Any]:
    """Convert analysis (and optional metrics) into a path-safe JSON-ready dictionary."""
    eff_thresholds = thresholds or LifecycleThresholds()
    payload: dict[str, Any] = {
        "ok": True,
        "mode": "dry-run-readonly",
        "as_of_date": analysis.as_of_date,
        "default_ttl_days": analysis.default_ttl_days,
        "total_entries": analysis.total_entries,
        "excluded_sensitive_count": analysis.excluded_sensitive_count,
        "rag_available": bool(analysis.rag_available),
        "rag_rulings_count": analysis.rag_rulings_count,
        "stale_candidates": [asdict(item) for item in analysis.stale_candidates],
        "conflicts": [asdict(item) for item in analysis.conflicts],
        "draft_candidates": [asdict(item) for item in analysis.draft_candidates],
    }
    if metrics is not None:
        passed_thresholds = (
            metrics.stale_conflict_detection_recall >= eff_thresholds.stale_conflict_detection_recall
            and metrics.draft_candidate_valid_rate >= eff_thresholds.draft_candidate_valid_rate
        )
        payload["ok"] = passed_thresholds
        payload["metrics"] = asdict(metrics)
        payload["thresholds"] = {
            "stale_conflict_detection_recall_min": eff_thresholds.stale_conflict_detection_recall,
            "draft_candidate_valid_rate_min": eff_thresholds.draft_candidate_valid_rate,
        }
    elif thresholds is not None:
        payload["thresholds"] = {
            "stale_conflict_detection_recall_min": eff_thresholds.stale_conflict_detection_recall,
            "draft_candidate_valid_rate_min": eff_thresholds.draft_candidate_valid_rate,
        }
    sanitized: dict[str, Any] = sanitize_payload(payload, known_paths=known_paths)
    for cand in sanitized.get("draft_candidates", ()):
        if isinstance(cand, dict) and isinstance(cand.get("markdown"), str):
            violations = validate_draft_markdown(
                cand["markdown"],
                existing_non_draft_doc_ids=existing_non_draft_doc_ids,
                deny_patterns=deny_patterns,
            )
            cand["violations"] = list(violations)
            cand["passed_w001_w008"] = len(violations) == 0
    return sanitized


__all__ = [
    "EmptySampleError",
    "InvalidInputError",
    "JsonMemorySource",
    "LifecycleThresholds",
    "MarkdownDirMemorySource",
    "MemorySource",
    "ParseInputError",
    "RagRulingSource",
    "ResourceUnavailableError",
    "SqliteRagRulingSource",
    "analysis_to_dict",
    "evaluate_lifecycle_with_fixtures",
    "is_private_filesystem_path",
    "load_thresholds",
    "mask_paths",
    "run_lifecycle_check",
    "sanitize_payload",
]
