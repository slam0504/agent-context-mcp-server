"""Offline read-only replay CLI for P1 range-get protocol and P2 token savings."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from typing import Any

import yaml

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from agent_context.evalkit.cases import load_cases
from agent_context.evalkit.gates import evaluate_manual_recall_drop
from agent_context.evalkit.run import _load_baseline_recall, _metrics, _score, _verify_frozen_files
from agent_context.mcp_server import _text, get_payload, search_payload
from agent_context.query.context import ProjectContext
from agent_context.query.engine import SearchFilters, run_get, run_search
from agent_context.query.ranker import load_ranker_config, ranker_version
from agent_context.query.snapshot import Freshness

PARTITIONS = ("calibration", "holdout")
MODE_KEYS = (
    "pre_p0_legacy_spaced",
    "default_legacy_spaced",
    "default_compact_json",
    "range5_compact_json",
    "range5_compact_mode",
)
P0_TOP_LEVEL_DIAGNOSTIC_KEYS = ("query_status", "ingest_integrity")
KNOWN_REFERENCE_BASELINES: dict[str, dict[str, int]] = {
    "real-c1-20261211-v2": {"chars": 402_358, "tokens": 157_247},
}
DEFAULT_GET_MAX_CHARS = 20_000
O200K_CACHE_KEY = "fb374d419588a4632f3f557e76b4b70aebbca790"


def _snapshot_tree(root: Path) -> dict[str, dict[str, Any]]:
    """Capture directory permissions and file permissions + SHA-256 digests under root."""
    dirs: dict[str, int] = {".": root.stat().st_mode & 0o777}
    files: dict[str, tuple[int, str]] = {}
    for entry in sorted(root.rglob("*")):
        rel = entry.relative_to(root).as_posix()
        mode = entry.stat().st_mode & 0o777
        if entry.is_dir():
            dirs[rel] = mode
        elif entry.is_file():
            digest = hashlib.sha256(entry.read_bytes()).hexdigest()
            files[rel] = (mode, digest)
    return {"dirs": dirs, "files": files}


def _resolve_baseline_path(frozen_dir: Path, explicit: Path | None) -> Path | None:
    if explicit is not None:
        return explicit.resolve(strict=True)
    results_dir = frozen_dir / "results"
    if not results_dir.is_dir():
        return None
    candidates = sorted(p for p in results_dir.glob("*-holdout.json") if p.is_file())
    return candidates[-1] if candidates else None


def _load_tiktoken_encoder() -> Any | None:
    """Load o200k_base strictly offline; return None if tiktoken or cached BPE data is unavailable."""
    try:
        import tiktoken  # type: ignore[import-not-found]
    except Exception:
        return None

    if "TIKTOKEN_CACHE_DIR" in os.environ:
        cache_dir = os.environ["TIKTOKEN_CACHE_DIR"]
        if not cache_dir or not (Path(cache_dir) / O200K_CACHE_KEY).is_file():
            return None
        try:
            return tiktoken.get_encoding("o200k_base")
        except Exception:
            return None

    if "DATA_GYM_CACHE_DIR" in os.environ:
        cache_dir = os.environ["DATA_GYM_CACHE_DIR"]
        if not cache_dir or not (Path(cache_dir) / O200K_CACHE_KEY).is_file():
            return None
        try:
            return tiktoken.get_encoding("o200k_base")
        except Exception:
            return None

    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    tiktoken_home_cache = (Path(xdg_cache) if xdg_cache else (Path.home() / ".cache")) / "tiktoken"
    candidates = (
        Path(tempfile.gettempdir()) / "data-gym-cache",
        tiktoken_home_cache,
        Path("/tmp/data-gym-cache"),
    )
    chosen = next((cand for cand in candidates if (cand / O200K_CACHE_KEY).is_file()), None)
    if chosen is None:
        return None

    os.environ["TIKTOKEN_CACHE_DIR"] = str(chosen)
    try:
        return tiktoken.get_encoding("o200k_base")
    except Exception:
        return None
    finally:
        os.environ.pop("TIKTOKEN_CACHE_DIR", None)


def _measure_pair(search_txt: str, get_txt: str, enc: Any | None) -> dict[str, int]:
    measured = {
        "chars": len(search_txt) + len(get_txt),
        "bytes": len(search_txt.encode("utf-8")) + len(get_txt.encode("utf-8")),
    }
    if enc is not None:
        measured["tokens"] = len(enc.encode_ordinary(search_txt)) + len(enc.encode_ordinary(get_txt))
    return measured


def _savings_ratios_against(
    totals: dict[str, int],
    base: int,
    *,
    exclude: tuple[str, ...] = (),
) -> dict[str, float]:
    keys = [k for k in MODE_KEYS if k not in exclude]
    if base <= 0:
        return {k: 0.0 for k in keys}
    return {k: round((base - totals[k]) / base, 6) for k in keys}


def _empty_mode_totals() -> dict[str, int]:
    return {k: 0 for k in MODE_KEYS}


def _replay_exit_code(report: dict[str, Any]) -> int:
    return 0 if report["verification_passed"] is True else 1


def _run_replay(
    frozen_dir: Path,
    *,
    baseline_path: Path | None,
    allow_no_tokens: bool = False,
    reference_chars: int | None = None,
    reference_tokens: int | None = None,
) -> dict[str, Any]:
    enc = _load_tiktoken_encoder()
    tokens_available = enc is not None
    if enc is None and not allow_no_tokens:
        raise RuntimeError(
            "offline o200k_base tokenizer unavailable; ensure tiktoken and cached o200k_base BPE exist or pass --allow-no-tokens"
        )

    manifest_bytes = (frozen_dir / "manifest.yaml").read_bytes()
    manifest = yaml.safe_load(manifest_bytes)
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()

    _verify_frozen_files(frozen_dir, manifest)
    before_tree = _snapshot_tree(frozen_dir)

    cases = load_cases(frozen_dir / "cases.yaml")
    ranker = load_ranker_config(frozen_dir / "config")
    current_ranker_version = ranker_version(ranker)
    now = datetime.fromisoformat(manifest["scored_at"])
    roots = frozenset(manifest["canonical_root_ids"])
    last_clean = manifest["last_clean_generation"]
    fresh = Freshness(
        observed_state="frozen_snapshot",
        reason=None,
        index_generation=int(manifest["index_generation"]),
        last_clean_generation=None if last_clean is None else int(last_clean),
        last_reconcile_completed_at=None,
        pending_work=None,
        stale=False,
    )

    total_chars = _empty_mode_totals()
    total_bytes = _empty_mode_totals()
    total_tokens = _empty_mode_totals()

    manual_positives_total = 0
    manual_positives_hit_at_5 = 0
    default_get_truncations = 0
    range5_get_truncations = 0
    candidate_range5_truncations = 0
    stale_violations = 0
    empty_segment_violations = 0
    generation_mismatch_violations = 0
    partitions_out: dict[str, Any] = {}

    db_uri = f"{(frozen_dir / 'index.sqlite3').resolve(strict=True).as_uri()}?mode=ro&immutable=1"
    conn = sqlite3.connect(db_uri, uri=True, isolation_level=None)
    query_only = False
    try:
        conn.execute("PRAGMA query_only=ON")
        query_only = bool(int(conn.execute("PRAGMA query_only").fetchone()[0]))
        if not query_only:
            raise RuntimeError("PRAGMA query_only did not enable read-only mode")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("BEGIN")

        for partition in PARTITIONS:
            manual_cases = [c for c in cases if c.partition == partition and c.mode == "manual"]
            scored_records: list[dict[str, Any]] = []
            case_summaries: list[dict[str, Any]] = []
            part_chars = _empty_mode_totals()
            part_bytes = _empty_mode_totals()
            part_tokens = _empty_mode_totals()

            for case in manual_cases:
                raw_ctx = case.project_context or {"source": "none", "project_ids": [], "trusted": False}
                ctx = ProjectContext(
                    raw_ctx["source"],
                    frozenset(raw_ctx["project_ids"]),
                    bool(raw_ctx["trusted"]),
                )
                ten = run_search(
                    conn,
                    query=case.prompt,
                    filters=SearchFilters(),
                    limit=10,
                    ranker=ranker,
                    now=now,
                    scope="default",
                    mode="manual",
                    project_context=ctx,
                    freshness=fresh,
                    canonical_root_ids=roots,
                )
                five = run_search(
                    conn,
                    query=case.prompt,
                    filters=SearchFilters(),
                    limit=5,
                    ranker=ranker,
                    now=now,
                    scope="default",
                    mode="manual",
                    project_context=ctx,
                    freshness=fresh,
                    canonical_root_ids=roots,
                )
                if five.results != ten.results[:5]:
                    raise RuntimeError(f"limit=5 results diverged from limit=10 prefix for case {case.id}")

                top5_groups = [h.content_group_id for h in five.results]
                scored = _score(case, top5_groups)
                scored_records.append(
                    {
                        "id": case.id,
                        "expected_total": len(case.expected_content_groups),
                        "new_search": {
                            **scored,
                            "like_truncated": five.like_truncated,
                        },
                    }
                )

                if five.freshness.stale:
                    stale_violations += 1

                parts = [
                    run_get(
                        conn,
                        h.source_root_id,
                        h.relative_path,
                        (h.start_line, h.end_line),
                        DEFAULT_GET_MAX_CHARS,
                        scope="default",
                        mode="manual",
                        project_context=ctx,
                        freshness=fresh,
                        canonical_root_ids=roots,
                    )
                    for h in five.results
                ]
                for h, part in zip(five.results, parts, strict=True):
                    if part.freshness.stale:
                        stale_violations += 1
                    if part.truncated:
                        candidate_range5_truncations += 1
                    if not part.segments or not any(h.snippet in seg.text for seg in part.segments):
                        empty_segment_violations += 1
                    if part.freshness.index_generation != five.freshness.index_generation:
                        generation_mismatch_violations += 1

                case_candidate_truncations = sum(1 for g in parts if g.truncated)

                is_positive = bool(case.expected_content_groups)
                case_summary: dict[str, Any] = {
                    "id": case.id,
                    "is_positive": is_positive,
                    "hit_at_5": scored["hit"],
                    "rank": None,
                    "default_truncated": None,
                    "range5_truncated": None,
                    "candidate_range5_truncations": case_candidate_truncations,
                }

                if is_positive:
                    manual_positives_total += 1
                    expected_set = frozenset(case.expected_content_groups)
                    hit_idx = next(
                        (idx for idx, h in enumerate(five.results) if h.content_group_id in expected_set),
                        None,
                    )
                    if hit_idx is not None:
                        manual_positives_hit_at_5 += 1
                        target_hit = five.results[hit_idx]
                        full_get = run_get(
                            conn,
                            target_hit.source_root_id,
                            target_hit.relative_path,
                            None,
                            DEFAULT_GET_MAX_CHARS,
                            scope="default",
                            mode="manual",
                            project_context=ctx,
                            freshness=fresh,
                            canonical_root_ids=roots,
                        )
                        if full_get.truncated:
                            default_get_truncations += 1

                        target_part = parts[hit_idx]
                        if target_part.truncated:
                            range5_get_truncations += 1

                        legacy_search_dict = search_payload(ten, compact=False)
                        pre_p0_search_dict = {
                            k: v for k, v in legacy_search_dict.items() if k not in P0_TOP_LEVEL_DIAGNOSTIC_KEYS
                        }
                        pre_p0_search_dict["ranker_version"] = str(manifest["ranker_version"])
                        pre_p0_search_txt = json.dumps(pre_p0_search_dict, ensure_ascii=False)
                        legacy_search_txt = json.dumps(legacy_search_dict, ensure_ascii=False)
                        legacy_get_txt = json.dumps(get_payload(full_get), ensure_ascii=False)
                        compact_search_txt = _text(search_payload(ten, compact=False), is_error=False).content[0].text
                        compact_get_txt = _text(get_payload(full_get), is_error=False).content[0].text

                        if json.loads(legacy_search_txt) != json.loads(compact_search_txt):
                            raise RuntimeError(f"compact JSON search mismatch for case {case.id}")
                        if json.loads(legacy_get_txt) != json.loads(compact_get_txt):
                            raise RuntimeError(f"compact JSON get mismatch for case {case.id}")

                        range5_search_txt = _text(search_payload(five, compact=False), is_error=False).content[0].text
                        range5_get_txt = _text(get_payload(target_part), is_error=False).content[0].text
                        range5_compact_search_txt = _text(
                            search_payload(five, compact=True), is_error=False
                        ).content[0].text

                        mode_texts = {
                            "pre_p0_legacy_spaced": (pre_p0_search_txt, legacy_get_txt),
                            "default_legacy_spaced": (legacy_search_txt, legacy_get_txt),
                            "default_compact_json": (compact_search_txt, compact_get_txt),
                            "range5_compact_json": (range5_search_txt, range5_get_txt),
                            "range5_compact_mode": (range5_compact_search_txt, range5_get_txt),
                        }
                        case_chars: dict[str, int] = {}
                        case_bytes: dict[str, int] = {}
                        case_tokens: dict[str, int] = {}
                        for mode_name, (s_txt, g_txt) in mode_texts.items():
                            m = _measure_pair(s_txt, g_txt, enc)
                            case_chars[mode_name] = m["chars"]
                            case_bytes[mode_name] = m["bytes"]
                            part_chars[mode_name] += m["chars"]
                            part_bytes[mode_name] += m["bytes"]
                            total_chars[mode_name] += m["chars"]
                            total_bytes[mode_name] += m["bytes"]
                            if tokens_available:
                                tok = m["tokens"]
                                case_tokens[mode_name] = tok
                                part_tokens[mode_name] += tok
                                total_tokens[mode_name] += tok

                        case_summary["rank"] = hit_idx + 1
                        case_summary["default_truncated"] = full_get.truncated
                        case_summary["range5_truncated"] = target_part.truncated
                        case_summary["chars"] = case_chars
                        case_summary["bytes"] = case_bytes
                        if tokens_available:
                            case_summary["tokens"] = case_tokens

                case_summaries.append(case_summary)

            partitions_out[partition] = {
                "metrics": _metrics(scored_records, "new_search"),
                "totals": {
                    "chars": part_chars,
                    "bytes": part_bytes,
                    "tokens": part_tokens if tokens_available else None,
                },
                "cases": case_summaries,
            }
    finally:
        try:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        finally:
            conn.close()

    _verify_frozen_files(frozen_dir, manifest)
    after_tree = _snapshot_tree(frozen_dir)
    if after_tree != before_tree:
        raise RuntimeError("frozen dataset directory tree changed during read-only replay")

    holdout_recall = partitions_out["holdout"]["metrics"]["group_recall@5"]
    baseline_info = _load_baseline_recall(baseline_path, "holdout")
    if baseline_info is None:
        holdout_gate = evaluate_manual_recall_drop(
            partition="holdout",
            current_recall=holdout_recall,
            baseline_recall=None,
        )
    else:
        holdout_gate = evaluate_manual_recall_drop(
            partition="holdout",
            current_recall=holdout_recall,
            baseline_recall=baseline_info.recall,
            baseline_sha256=baseline_info.sha256,
            baseline_partition=baseline_info.partition or "holdout",
            baseline_metric=baseline_info.metric,
        )

    missed_positive_violations = manual_positives_total - manual_positives_hit_at_5
    protocol_checks = {
        "all_passed": (
            manual_positives_total > 0
            and missed_positive_violations == 0
            and stale_violations == 0
            and range5_get_truncations == 0
            and candidate_range5_truncations == 0
            and empty_segment_violations == 0
            and generation_mismatch_violations == 0
        ),
        "missed_positive_violations": missed_positive_violations,
        "stale_violations": stale_violations,
        "range5_truncation_violations": range5_get_truncations,
        "candidate_range5_truncations": candidate_range5_truncations,
        "empty_segment_violations": empty_segment_violations,
        "generation_mismatch_violations": generation_mismatch_violations,
    }

    totals = {
        "chars": total_chars,
        "bytes": total_bytes,
        "tokens": total_tokens if tokens_available else None,
    }
    p0_diagnostic_overhead = {
        "chars": total_chars["default_legacy_spaced"] - total_chars["pre_p0_legacy_spaced"],
        "bytes": total_bytes["default_legacy_spaced"] - total_bytes["pre_p0_legacy_spaced"],
        "tokens": (
            total_tokens["default_legacy_spaced"] - total_tokens["pre_p0_legacy_spaced"]
        )
        if tokens_available
        else None,
    }
    savings_ratio_vs_pre_p0 = {
        "chars": _savings_ratios_against(
            total_chars,
            total_chars["pre_p0_legacy_spaced"],
            exclude=("pre_p0_legacy_spaced",),
        ),
        "bytes": _savings_ratios_against(
            total_bytes,
            total_bytes["pre_p0_legacy_spaced"],
            exclude=("pre_p0_legacy_spaced",),
        ),
        "tokens": (
            _savings_ratios_against(
                total_tokens,
                total_tokens["pre_p0_legacy_spaced"],
                exclude=("pre_p0_legacy_spaced",),
            )
            if tokens_available
            else None
        ),
    }
    savings_ratio_vs_default = {
        "chars": _savings_ratios_against(
            total_chars,
            total_chars["default_legacy_spaced"],
            exclude=("pre_p0_legacy_spaced", "default_legacy_spaced"),
        ),
        "bytes": _savings_ratios_against(
            total_bytes,
            total_bytes["default_legacy_spaced"],
            exclude=("pre_p0_legacy_spaced", "default_legacy_spaced"),
        ),
        "tokens": (
            _savings_ratios_against(
                total_tokens,
                total_tokens["default_legacy_spaced"],
                exclude=("pre_p0_legacy_spaced", "default_legacy_spaced"),
            )
            if tokens_available
            else None
        ),
    }

    dataset_version = str(manifest["dataset_version"])
    if reference_chars is None and reference_tokens is None and dataset_version in KNOWN_REFERENCE_BASELINES:
        ref_chars: int | None = KNOWN_REFERENCE_BASELINES[dataset_version]["chars"]
        ref_tokens: int | None = KNOWN_REFERENCE_BASELINES[dataset_version]["tokens"]
    else:
        ref_chars = reference_chars
        ref_tokens = reference_tokens

    if ref_chars is None and ref_tokens is None:
        reference_baseline_comparison: dict[str, Any] | None = None
    else:
        matches_chars = (total_chars["pre_p0_legacy_spaced"] == ref_chars) if ref_chars is not None else True
        matches_tokens = (
            (total_tokens["pre_p0_legacy_spaced"] == ref_tokens)
            if (ref_tokens is not None and tokens_available)
            else (True if ref_tokens is None else None)
        )
        matches_reference = bool(matches_chars and (matches_tokens is True))
        reference_baseline_comparison = {
            "reference_chars": ref_chars,
            "reference_tokens": ref_tokens,
            "pre_p0_reconstructed_chars": total_chars["pre_p0_legacy_spaced"],
            "pre_p0_reconstructed_tokens": total_tokens["pre_p0_legacy_spaced"] if tokens_available else None,
            "post_p0_default_legacy_chars": total_chars["default_legacy_spaced"],
            "post_p0_default_legacy_tokens": total_tokens["default_legacy_spaced"] if tokens_available else None,
            "p0_overhead_chars": total_chars["default_legacy_spaced"] - total_chars["pre_p0_legacy_spaced"],
            "p0_overhead_tokens": (
                total_tokens["default_legacy_spaced"] - total_tokens["pre_p0_legacy_spaced"]
            )
            if tokens_available
            else None,
            "matches_reference_chars": (
                (total_chars["pre_p0_legacy_spaced"] == ref_chars) if ref_chars is not None else None
            ),
            "matches_reference_tokens": matches_tokens if ref_tokens is not None else None,
            "matches_reference": matches_reference,
            "savings_ratio_vs_reference": {
                "chars": (
                    _savings_ratios_against(total_chars, ref_chars, exclude=("pre_p0_legacy_spaced",))
                    if ref_chars is not None
                    else None
                ),
                "tokens": (
                    _savings_ratios_against(total_tokens, ref_tokens, exclude=("pre_p0_legacy_spaced",))
                    if (ref_tokens is not None and tokens_available)
                    else None
                ),
            },
        }

    verification_passed = bool(
        protocol_checks["all_passed"]
        and holdout_gate["status"] == "pass"
        and (tokens_available or allow_no_tokens)
        and (
            reference_baseline_comparison is None
            or reference_baseline_comparison["matches_reference"] is not False
        )
    )

    return {
        "run_at": datetime.now(timezone.utc).isoformat(),
        "dataset_version": dataset_version,
        "manifest_sha256": manifest_sha256,
        "frozen_ranker_version": str(manifest["ranker_version"]),
        "current_ranker_version": current_ranker_version,
        "connection_mode": "mode=ro&immutable=1",
        "query_only": query_only,
        "verification_passed": verification_passed,
        "manual_positives_total": manual_positives_total,
        "manual_positives_hit_at_5": manual_positives_hit_at_5,
        "default_get_truncations": default_get_truncations,
        "range5_get_truncations": range5_get_truncations,
        "protocol_checks": protocol_checks,
        "holdout_recall_gate": holdout_gate,
        "tokens_available": tokens_available,
        "totals": totals,
        "p0_diagnostic_overhead": p0_diagnostic_overhead,
        "savings_ratio_vs_pre_p0_legacy": savings_ratio_vs_pre_p0,
        "savings_ratio_vs_default_legacy": savings_ratio_vs_default,
        "reference_baseline_comparison": reference_baseline_comparison,
        "partitions": partitions_out,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Read-only immutable replay for P1 protocol and P2 token savings.",
        epilog="Example: python scripts/replay_token_eval.py --frozen eval/local/real-c1-20261211-v2 --out .scratch/replay/report.json",
    )
    parser.add_argument("--frozen", type=Path, required=True, help="Path to frozen dataset directory.")
    parser.add_argument("--out", type=Path, required=True, help="Output JSON report path (outside --frozen).")
    parser.add_argument(
        "--baseline-holdout",
        type=Path,
        default=None,
        help="Optional holdout baseline JSON (defaults to latest *-holdout.json in <frozen>/results).",
    )
    parser.add_argument(
        "--allow-no-tokens",
        action="store_true",
        default=False,
        help="Allow replay without offline o200k_base tokenizer (tokens reported as null).",
    )
    parser.add_argument(
        "--reference-chars",
        type=int,
        default=None,
        help="Optional expected pre-P0 baseline character total for reference comparison.",
    )
    parser.add_argument(
        "--reference-tokens",
        type=int,
        default=None,
        help="Optional expected pre-P0 baseline token total for reference comparison.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        frozen_dir = args.frozen.resolve(strict=True)
    except OSError as exc:
        print(f"error: frozen dataset directory unavailable: {exc.__class__.__name__}", file=sys.stderr)
        return 2

    out_path = args.out.resolve(strict=False)
    if out_path == frozen_dir or frozen_dir in out_path.parents:
        print("error: --out must not point inside --frozen directory", file=sys.stderr)
        return 2

    try:
        baseline_path = _resolve_baseline_path(frozen_dir, args.baseline_holdout)
    except OSError as exc:
        print(f"error: baseline holdout report unavailable: {exc.__class__.__name__}", file=sys.stderr)
        return 2

    try:
        report = _run_replay(
            frozen_dir,
            baseline_path=baseline_path,
            allow_no_tokens=args.allow_no_tokens,
            reference_chars=args.reference_chars,
            reference_tokens=args.reference_tokens,
        )
    except Exception as exc:
        print(f"error: replay failed: {exc}", file=sys.stderr)
        return 1

    previous_umask = os.umask(0o077)
    try:
        out_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    finally:
        os.umask(previous_umask)

    summary = {
        "dataset_version": report["dataset_version"],
        "verification_passed": report["verification_passed"],
        "manual_positives_total": report["manual_positives_total"],
        "manual_positives_hit_at_5": report["manual_positives_hit_at_5"],
        "default_get_truncations": report["default_get_truncations"],
        "range5_get_truncations": report["range5_get_truncations"],
        "protocol_checks": report["protocol_checks"],
        "holdout_recall_gate": report["holdout_recall_gate"],
        "tokens_available": report["tokens_available"],
        "totals": report["totals"],
        "p0_diagnostic_overhead": report["p0_diagnostic_overhead"],
        "savings_ratio_vs_pre_p0_legacy": report["savings_ratio_vs_pre_p0_legacy"],
        "savings_ratio_vs_default_legacy": report["savings_ratio_vs_default_legacy"],
        "reference_baseline_comparison": report["reference_baseline_comparison"],
    }
    print(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False))
    return _replay_exit_code(report)


if __name__ == "__main__":
    raise SystemExit(main())
