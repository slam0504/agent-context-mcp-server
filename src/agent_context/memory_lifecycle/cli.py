"""Read-only dry-run CLI for MemoryLifecycle (M7).

Usage:
    python -m agent_context.memory_lifecycle.cli (--memory-dir DIR | --memory-fixture FILE)
        [--rag-db FILE] [--as-of YYYY-MM-DD] [--ttl-days 90]
        [--min-verifications 2] [--labels-fixture FILE] [--draft-fixture FILE]
        [--thresholds FILE]

Strictly read-only: never writes back to local memory or modifies SQLite.
"""
from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import date
import json
from pathlib import Path
import sys
from typing import Any, NoReturn, TextIO

from agent_context.memory_lifecycle.domain import (
    DEFAULT_MIN_VERIFICATIONS,
    DEFAULT_TTL_DAYS,
    EmptySampleError,
    InvalidInputError,
    compute_draft_candidate_valid_rate,
    compute_stale_conflict_detection_recall,
    parse_iso_date,
    validate_draft_markdown,
)
from agent_context.memory_lifecycle.use_case import (
    JsonMemorySource,
    MarkdownDirMemorySource,
    ParseInputError,
    ResourceUnavailableError,
    SqliteRagRulingSource,
    analysis_to_dict,
    is_private_filesystem_path,
    load_thresholds,
    mask_paths,
    run_lifecycle_check,
    sanitize_payload,
)

EXIT_OK: int = 0
EXIT_FAILED: int = 1
EXIT_RESOURCE_UNAVAILABLE: int = 2
EXIT_PARSE_ERROR: int = 3
EXIT_USAGE_ERROR: int = 64


class _CliUsageError(Exception):
    """Raised on CLI argument errors to map cleanly to exit 64."""


class _LifecycleArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _CliUsageError(message)

    def exit(self, status: int = 0, message: str | None = None) -> NoReturn:
        raise _CliUsageError((message or "").strip())


def _build_parser() -> _LifecycleArgumentParser:
    parser = _LifecycleArgumentParser(
        prog="python -m agent_context.memory_lifecycle.cli",
        add_help=False,
    )
    src_group = parser.add_mutually_exclusive_group(required=True)
    src_group.add_argument("--memory-dir", type=Path, default=None)
    src_group.add_argument("--memory-fixture", type=Path, default=None)

    parser.add_argument("--rag-db", type=Path, default=None)
    parser.add_argument("--as-of", type=str, default=None)
    parser.add_argument("--ttl-days", type=int, default=DEFAULT_TTL_DAYS)
    parser.add_argument("--min-verifications", type=int, default=DEFAULT_MIN_VERIFICATIONS)
    parser.add_argument("--labels-fixture", type=Path, default=None)
    parser.add_argument("--draft-fixture", type=Path, default=None)
    parser.add_argument("--thresholds", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true", default=True)
    return parser


def _emit(
    exit_code: int,
    payload: dict[str, Any],
    *,
    stdout: TextIO,
    known_paths: Sequence[str | Path],
) -> int:
    sanitized = sanitize_payload(payload, known_paths=known_paths)
    stdout.write(json.dumps(sanitized, ensure_ascii=False, sort_keys=True) + "\n")
    stdout.flush()
    return exit_code


def _error_payload(code: str, message: str, *, known_paths: Sequence[str | Path]) -> dict[str, Any]:
    return {
        "ok": False,
        "mode": "dry-run-readonly",
        "error": {
            "code": code,
            "message": mask_paths(message, known_paths=known_paths),
        },
    }


def _load_json_samples(path: Path, label: str) -> list[dict[str, Any]]:
    if is_private_filesystem_path(path):
        raise ResourceUnavailableError(f"{label} path in .private is forbidden")
    if not path.is_file():
        raise ResourceUnavailableError(f"{label} file not found")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ParseInputError(f"failed to parse {label} JSON: {exc}") from exc
    samples = raw.get("samples") if isinstance(raw, dict) else raw
    if not isinstance(samples, list):
        raise ParseInputError(f"{label} must contain a list of samples")
    for idx, item in enumerate(samples):
        if not isinstance(item, dict):
            raise ParseInputError(f"{label} sample[{idx}] must be an object")
    return samples


def run(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO = sys.stdout,
    stderr: TextIO = sys.stderr,
) -> int:
    """Execute memory lifecycle dry-run CLI and return contract exit code."""
    del stderr  # Structured JSON output goes solely to stdout without raw path leaks.
    parser = _build_parser()
    args_list = list(sys.argv[1:] if argv is None else argv)
    known_paths: list[str | Path] = [Path.home()]

    if any(tok in ("-h", "--help") for tok in args_list):
        return _emit(
            EXIT_OK,
            {
                "ok": True,
                "mode": "dry-run-readonly",
                "usage": (
                    "python -m agent_context.memory_lifecycle.cli "
                    "(--memory-dir DIR | --memory-fixture FILE) "
                    "[--rag-db FILE] [--as-of YYYY-MM-DD] [--ttl-days 90] "
                    "[--min-verifications 2] [--labels-fixture FILE] "
                    "[--draft-fixture FILE] [--thresholds FILE]"
                ),
            },
            stdout=stdout,
            known_paths=known_paths,
        )

    try:
        parsed = parser.parse_args(args_list)
    except _CliUsageError as exc:
        return _emit(
            EXIT_USAGE_ERROR,
            _error_payload("USAGE_ERROR", str(exc) or "invalid CLI arguments", known_paths=known_paths),
            stdout=stdout,
            known_paths=known_paths,
        )

    for opt_path in (
        parsed.memory_dir,
        parsed.memory_fixture,
        parsed.rag_db,
        parsed.labels_fixture,
        parsed.draft_fixture,
        parsed.thresholds,
    ):
        if opt_path is not None:
            if opt_path.is_absolute():
                known_paths.append(opt_path)
            resolved_opt = opt_path.resolve()
            if resolved_opt.is_absolute():
                known_paths.append(resolved_opt)

    as_of_str = parsed.as_of if parsed.as_of is not None else date.today().isoformat()
    if parse_iso_date(as_of_str) is None:
        return _emit(
            EXIT_USAGE_ERROR,
            _error_payload("USAGE_ERROR", f"invalid --as-of date: {as_of_str!r}", known_paths=known_paths),
            stdout=stdout,
            known_paths=known_paths,
        )
    if parsed.ttl_days < 1 or parsed.min_verifications < 1:
        return _emit(
            EXIT_USAGE_ERROR,
            _error_payload(
                "USAGE_ERROR",
                "--ttl-days and --min-verifications must be >= 1",
                known_paths=known_paths,
            ),
            stdout=stdout,
            known_paths=known_paths,
        )

    memory_source = (
        MarkdownDirMemorySource(parsed.memory_dir)
        if parsed.memory_dir is not None
        else JsonMemorySource(parsed.memory_fixture)
    )
    rag_source = SqliteRagRulingSource(parsed.rag_db)

    try:
        eff_thresholds = load_thresholds(parsed.thresholds)
        rag_available, rulings = rag_source.load_rulings()
        analysis = run_lifecycle_check(
            memory_source,
            rag_source,
            as_of=as_of_str,
            default_ttl_days=parsed.ttl_days,
            min_verification_count=parsed.min_verifications,
            preloaded_rulings=(rag_available, rulings),
        )

        metrics_block: dict[str, Any] = {}
        ok = True
        non_draft_doc_ids = tuple(
            r.doc_id for r in rulings if r.status.strip().lower() != "draft"
        )
        payload = analysis_to_dict(
            analysis,
            thresholds=eff_thresholds if parsed.thresholds is not None else None,
            known_paths=known_paths,
            existing_non_draft_doc_ids=non_draft_doc_ids,
        )

        if parsed.labels_fixture is not None:
            label_rows = _load_json_samples(parsed.labels_fixture, "labels_fixture")
            detected_ids = {c.entry_id for c in analysis.stale_candidates} | {
                c.entry_id for c in analysis.conflicts
            }
            recall_samples: list[dict[str, Any]] = []
            for idx, row in enumerate(label_rows):
                mem_id = str(row.get("memory_id") or row.get("entry_id") or "").strip()
                expected = row.get("expected_stale_or_conflict")
                if not mem_id or not isinstance(expected, bool):
                    raise ParseInputError(
                        f"labels_fixture sample[{idx}] requires memory_id and boolean expected_stale_or_conflict"
                    )
                recall_samples.append(
                    {
                        "memory_id": mem_id,
                        "expected_stale_or_conflict": expected,
                        "detected_stale_or_conflict": mem_id in detected_ids,
                    }
                )
            recall, tp, actual_pos = compute_stale_conflict_detection_recall(recall_samples)
            metrics_block["stale_conflict_detection_recall"] = recall
            metrics_block["stale_conflict_true_positives"] = tp
            metrics_block["stale_conflict_actual_positives"] = actual_pos
            if recall < eff_thresholds.stale_conflict_detection_recall:
                ok = False

        if parsed.draft_fixture is not None:
            draft_rows = _load_json_samples(parsed.draft_fixture, "draft_fixture")
            draft_samples: list[dict[str, Any]] = []
            for idx, row in enumerate(draft_rows):
                cand_id = str(row.get("candidate_id") or "").strip()
                markdown = row.get("markdown")
                if not cand_id or not isinstance(markdown, str):
                    raise ParseInputError(
                        f"draft_fixture sample[{idx}] requires candidate_id and string markdown"
                    )
                violations = validate_draft_markdown(
                    markdown,
                    existing_non_draft_doc_ids=non_draft_doc_ids,
                )
                draft_samples.append(
                    {
                        "candidate_id": cand_id,
                        "passed_w001_w008": len(violations) == 0,
                        "violations": list(violations),
                    }
                )
            valid_rate, valid_count, total_count = compute_draft_candidate_valid_rate(draft_samples)
            metrics_block["draft_candidate_valid_rate"] = valid_rate
            metrics_block["draft_valid_count"] = valid_count
            metrics_block["draft_total_count"] = total_count
            if valid_rate < eff_thresholds.draft_candidate_valid_rate:
                ok = False
        elif parsed.labels_fixture is not None:
            cand_samples = [
                {
                    "candidate_id": cand["candidate_id"],
                    "passed_w001_w008": cand["passed_w001_w008"],
                }
                for cand in payload["draft_candidates"]
            ]
            valid_rate, valid_count, total_count = compute_draft_candidate_valid_rate(cand_samples)
            metrics_block["draft_candidate_valid_rate"] = valid_rate
            metrics_block["draft_valid_count"] = valid_count
            metrics_block["draft_total_count"] = total_count
            if valid_rate < eff_thresholds.draft_candidate_valid_rate:
                ok = False

        if metrics_block:
            payload["metrics"] = metrics_block
            payload["thresholds"] = {
                "stale_conflict_detection_recall_min": eff_thresholds.stale_conflict_detection_recall,
                "draft_candidate_valid_rate_min": eff_thresholds.draft_candidate_valid_rate,
            }
            payload["ok"] = ok

        return _emit(
            EXIT_OK if ok else EXIT_FAILED,
            payload,
            stdout=stdout,
            known_paths=known_paths,
        )
    except EmptySampleError as exc:
        return _emit(
            EXIT_FAILED,
            _error_payload("EMPTY_SAMPLE", str(exc), known_paths=known_paths),
            stdout=stdout,
            known_paths=known_paths,
        )
    except ResourceUnavailableError as exc:
        return _emit(
            EXIT_RESOURCE_UNAVAILABLE,
            _error_payload("RESOURCE_UNAVAILABLE", str(exc), known_paths=known_paths),
            stdout=stdout,
            known_paths=known_paths,
        )
    except (ParseInputError, InvalidInputError) as exc:
        return _emit(
            EXIT_PARSE_ERROR,
            _error_payload("PARSE_ERROR", str(exc), known_paths=known_paths),
            stdout=stdout,
            known_paths=known_paths,
        )


def main() -> int:
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
